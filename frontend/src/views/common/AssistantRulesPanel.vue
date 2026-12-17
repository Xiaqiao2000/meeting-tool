<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { ApiError, apiRequest, sessionUnauthorizedEvent } from '@/api/client'
import AppModal from '@/components/AppModal.vue'
import ModelPicker from '@/components/ModelPicker.vue'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'

interface Rules {
  version: string
  agent: string
  business: string
}
interface Revision extends Rules {
  changed_at: string
  actor: string
  action: 'save' | 'reset'
}
interface CatalogItem {
  name?: string
  code?: string
  label: string
  description?: string
}
interface RulesCatalog {
  tools: CatalogItem[]
  canonical_tools?: CatalogItem[]
  features: string[]
  periods: CatalogItem[]
  statuses: CatalogItem[]
  previous_tools: CatalogItem[]
}
interface Settings extends Rules {
  is_default: boolean
  history: Revision[]
  catalog?: RulesCatalog
}
interface PreviewStep {
  stage: string
  detail: string
}
interface PreviewCall {
  tool: string
  label?: string
  args?: Record<string, unknown> | null
}
interface PreviewFailureDetail {
  reason?: string
  suggestion?: string
  reference?: string
}
interface Preview {
  tool: string
  label: string
  planned: boolean
  notice: string
  status?: string
  degraded?: boolean
  action?: string
  protocol?: string
  args?: Record<string, unknown> | null
  calls?: PreviewCall[]
  model_label?: string
  raw_plan?: Record<string, unknown> | null
  local_fallback?: { tool: string; label: string }
  rejected_reason?: string
  failure_reason?: string
  failure_detail?: PreviewFailureDetail | string | null
  steps?: PreviewStep[]
}

const store = useAppStore()
const emit = defineEmits<{ accessDenied: [status: 401 | 403] }>()
const endpoint = '/api/assistant/rules'
const lifetime = new AbortController()
const signal = lifetime.signal
const fields = { agent: '工具选择规则', business: '业务口径说明' }
const saved = ref<Settings | null>(null)
const draft = reactive({ agent: '', business: '' })
const viewing = ref<Revision | null>(null)
const previousTool = ref('notes')
const testModelId = ref('')
const question = ref('给我简单总结下')
const result = ref<Preview | null>(null)
const error = ref('')
const stale = ref(false)
type Action = 'load' | 'save' | 'reset' | 'preview'
const busy = ref<Action | null>(null)

// Quick helper snippets for business admins to append common conventions without writing prompts from scratch.
const quickSnippets = [
  {
    label: '+ 补充业务术语映射',
    target: 'business' as const,
    text: '\n- 术语映射：「告警/故障」等同「生产事件」，「发版/上线」相关排障归类到「发布与变更」经验。'
  },
  {
    label: '+ 强调简洁结论优先',
    target: 'agent' as const,
    text: '\n- 回答偏好：先用 1 句话给明确结论，再分点列不超过 3 条核心依据，不堆砌客套话。'
  },
  {
    label: '+ 成员任务查询提示',
    target: 'agent' as const,
    text: '\n- 当用户提及具体成员姓名查询待办或逾期事项时，按该经办人姓名筛选任务并保留筛选条件；找不到目标成员时提示未找到，切勿放宽到全站。'
  }
]

const dirty = computed(() => !!saved.value &&
  (saved.value.agent !== draft.agent || saved.value.business !== draft.business))

function validRule(text: string) {
  return !!text.trim() && Array.from(text).length <= 8000
}

const valid = computed(() => Object.values(draft).every(validRule))
const blocked = computed(() => !!busy.value || stale.value || !saved.value)
const canPreview = computed(() => !blocked.value && valid.value && !!question.value.trim())

const previousToolOptions = computed(() => {
  if (saved.value?.catalog?.previous_tools?.length) {
    return saved.value.catalog.previous_tools
  }
  return [
    { code: '', label: '无上轮工具' },
    { code: 'notes', label: '上轮：查找经验' },
    { code: 'note', label: '上轮：经验原文与处理过程' },
    { code: 'projects', label: '上轮：全站项目概况' },
    { code: 'project', label: '上轮：单个项目进展' },
    { code: 'tasks', label: '上轮：团队任务与整改' },
    { code: 'meetings', label: '上轮：会议列表' }
  ]
})

const previewCalls = computed<PreviewCall[]>(() => {
  if (!result.value) return []
  if (result.value.calls?.length) return result.value.calls
  if (result.value.tool && result.value.args && Object.keys(result.value.args).length) {
    return [{ tool: result.value.tool, label: result.value.label, args: result.value.args }]
  }
  return []
})

const previewFailure = computed(() => {
  const r = result.value
  if (!r) return null
  const detailObj = typeof r.failure_detail === 'object' && r.failure_detail ? r.failure_detail : null
  const detailText = typeof r.failure_detail === 'string' ? r.failure_detail.trim() : ''
  const reason = (r.failure_reason || detailObj?.reason || detailText || r.rejected_reason || '').trim()
  const isErrorOrDegraded = r.status === 'error' || r.status === 'degraded' || !!r.degraded || !!reason
  if (!isErrorOrDegraded) return null
  const fallbackTool = r.local_fallback?.tool || (!r.planned ? r.tool : '')
  const fallbackLabel = r.local_fallback?.label || (!r.planned ? r.label : '')
  return {
    reason: reason || '模型决策失败或结果未通过校验',
    suggestion: detailObj?.suggestion?.trim() || '',
    reference: detailObj?.reference?.trim() || '',
    degraded: !!r.degraded || r.status === 'degraded' || (!r.planned && !!fallbackTool),
    fallbackText: fallbackTool ? `${fallbackLabel || fallbackTool}（${fallbackTool}）` : ''
  }
})

function protocolLabel(protocol?: string) {
  if (!protocol) return ''
  const map: Record<string, string> = {
    native_tools: '原生工具调用',
    json_fallback: '文本指令兼容',
    text: '纯文本对话',
    tools: '原生 Tool Calling',
    json_protocol: '结构化 JSON 协议',
    json: '结构化 JSON 协议',
    local: '本地兜底'
  }
  return map[protocol] || protocol
}

function formatArgs(args?: Record<string, unknown> | null) {
  if (!args) return ''
  const entries = Object.entries(args).filter(([, v]) => v !== undefined && v !== null && v !== '')
  if (!entries.length) return ''
  return entries
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
    .join('，')
}

watch([draft, question, previousTool, testModelId], () => { result.value = null })

function setDraft(row: Rules) {
  draft.agent = row.agent
  draft.business = row.business
}

function appendSnippet(snippet: { target: 'agent' | 'business'; text: string }) {
  if (blocked.value) return
  draft[snippet.target] = (draft[snippet.target] || '').trimEnd() + snippet.text
  store.toast('已插入常用规则模板，请按需微调后保存', 'info')
}

function restoreRevision() {
  if (!viewing.value || blocked.value) return
  if (dirty.value && !window.confirm('带入此版本会替换两份尚未保存的规则，确定继续吗？')) return
  setDraft(viewing.value)
  viewing.value = null
  error.value = ''
  store.toast('历史版本已带入编辑器，保存后才会生效', 'info')
}

function clearSession() {
  lifetime.abort()
  saved.value = viewing.value = result.value = null
  draft.agent = draft.business = question.value = ''
  testModelId.value = previousTool.value = ''
  error.value = '登录会话已失效，请重新登录。'
}

async function run(action: Action) {
  if (busy.value || signal.aborted || !store.isManager.value) return
  if (action !== 'load' && blocked.value) return
  if (action === 'load' && dirty.value && !window.confirm('重新加载会丢弃尚未保存的规则，确定继续吗？')) return
  if (action === 'save' && (!dirty.value || !valid.value)) return
  if (action === 'preview' && !canPreview.value) return
  if (action === 'reset' && !window.confirm('确定将两份规则恢复为系统默认？未保存的修改将丢失，恢复后全站立即生效。')) return

  busy.value = action
  error.value = ''
  result.value = null
  try {
    const payload = { action, version: saved.value?.version }
    if (action === 'preview') {
      const body: Record<string, unknown> = {
        ...payload,
        ...draft,
        question: question.value.trim(),
        previous_tool: previousTool.value
      }
      if (testModelId.value) {
        body.model_id = testModelId.value
      }
      const data = await apiRequest<Preview>(endpoint, { method: 'POST', body, signal })
      if (!signal.aborted) result.value = data
      return
    }
    const body = action === 'save' ? { ...payload, ...draft } : payload
    const data = await apiRequest<Settings>(endpoint, action === 'load' ? { signal } : { method: 'POST', body, signal })
    if (signal.aborted) return
    saved.value = data
    stale.value = false
    setDraft(data)
    const allowedPrev = data.catalog?.previous_tools?.map(item => item.code ?? '') ?? []
    if (allowedPrev.length && !allowedPrev.includes(previousTool.value)) {
      previousTool.value = allowedPrev[0]
    }
    if (action !== 'load') store.toast(action === 'save' ? '助手规则已生效' : '已恢复默认规则', 'success')
  } catch (reason) {
    if (signal.aborted) return
    if (reason instanceof ApiError) {
      if (reason.status === 401 || reason.status === 403) {
        clearSession()
        emit('accessDenied', reason.status)
        return
      }
      if (reason.status === 409) stale.value = true
      error.value = reason.message
    } else {
      error.value = '请求未完成，请检查网络后重试。'
    }
  } finally {
    busy.value = null
  }
}

function isDirty() {
  return dirty.value
}
function confirmLeave() {
  return !dirty.value || window.confirm('助手规则尚未保存，确定放弃修改并离开吗？')
}
function resetSession() {
  clearSession()
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}
defineExpose({ isDirty, confirmLeave, resetSession })

watch(
  [store.isManager, () => store.state.user?.id, () => store.state.user?.role],
  clearSession,
  { flush: 'sync' }
)
onBeforeRouteLeave(confirmLeave)
onBeforeRouteUpdate((to) => {
  const tab = Array.isArray(to.query.tab) ? to.query.tab[0] : to.query.tab
  return tab === 'assistant' || tab === 'ai' || confirmLeave()
})
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  window.addEventListener(sessionUnauthorizedEvent, clearSession)
  void run('load')
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  window.removeEventListener(sessionUnauthorizedEvent, clearSession)
  lifetime.abort()
})
</script>

<template>
  <section v-if="store.isManager.value" class="panel rules" aria-label="AI 助手规则管理">
    <header class="row">
      <h2 class="t-h3">助手规则</h2>
      <span v-if="saved" class="tag tag-processing">{{ saved.is_default ? '系统默认' : '自定义规则' }}</span>
      <span v-if="dirty" class="tag tag-warning">未保存</span>
      <button type="button" class="btn btn-text push" :disabled="!!busy || signal.aborted" @click="run('load')">
        {{ busy === 'load' ? '读取中…' : '重新加载' }}
      </button>
      <button type="button" class="btn" :disabled="blocked || saved?.is_default" @click="run('reset')">
        {{ busy === 'reset' ? '恢复中…' : '恢复默认' }}
      </button>
      <button type="button" class="btn btn-primary" :disabled="blocked || !dirty || !valid" @click="run('save')">
        {{ busy === 'save' ? '保存中…' : '保存并生效' }}
      </button>
    </header>

    <p v-if="error" class="feedback problem" role="alert">
      {{ error }} <span v-if="stale && dirty">请先复制需要保留的修改，再重新加载。</span>
    </p>

    <template v-if="saved">
      <p class="t-sm t-2 mt-2">
        agent.md 设置追问和工具选择，business.md 定义术语和统计口径。请勿填写密钥或敏感信息。
      </p>

      <!-- Visual quick helpers -->
      <div class="snippet-bar mt-3">
        <span class="t-xs t-3">常用规则</span>
        <button
          v-for="s in quickSnippets"
          :key="s.label"
          type="button"
          class="btn btn-sm"
          :disabled="blocked"
          @click="appendSnippet(s)"
        >
          {{ s.label }}
        </button>
      </div>

      <div class="editors mt-4">
        <label v-for="(name, key) in fields" :key="key">
          <span class="row mb-2">
            <strong>{{ name }}</strong>
            <span class="t-sm t-2">{{ key }}.md</span>
            <span v-if="!draft[key].trim()" class="t-error t-xs push">内容不能为空</span>
            <span v-else class="t-xs push" :class="validRule(draft[key]) ? 't-2' : 't-error'">
              {{ Array.from(draft[key]).length }} / 8000
            </span>
          </span>
          <textarea
            v-model="draft[key]"
            class="textarea"
            :aria-label="name + ' ' + key + '.md'"
            :readonly="!!busy"
            :aria-invalid="!validRule(draft[key])"
            spellcheck="false"
          />
        </label>
      </div>

      <!-- Dynamic read-only tool catalog & enum reference -->
      <details v-if="saved.catalog">
        <summary>工具与参数 <span class="t-xs t-2">只读 · 自动同步</span></summary>
        <div class="catalog-grid">
          <div class="catalog-card">
            <h4>可用工具（tool）</h4>
            <div class="catalog-tags">
              <span
                v-for="t in saved.catalog.canonical_tools ?? saved.catalog.tools"
                :key="t.name"
                class="catalog-chip"
                :title="t.description || undefined"
              >
                <code>{{ t.name }}</code> {{ t.label }}
              </span>
            </div>
          </div>
          <div class="catalog-card">
            <h4>状态与时间枚举</h4>
            <div v-if="saved.catalog.statuses?.length" class="t-xs t-2 mb-2">
              <strong>status：</strong>
              <span v-for="s in saved.catalog.statuses" :key="s.code" class="mr-2">
                <code>{{ s.code }}</code>({{ s.label }})
              </span>
            </div>
            <div v-if="saved.catalog.periods?.length" class="t-xs t-2 mb-2">
              <strong>period：</strong>
              <span v-for="p in saved.catalog.periods" :key="p.code" class="mr-2">
                <code>{{ p.code }}</code>({{ p.label }})
              </span>
            </div>
            <div v-if="saved.catalog.features?.length" class="t-xs t-2">
              <strong>功能入口（open_guide.feature）：</strong>{{ saved.catalog.features.join('、') }}
            </div>
          </div>
        </div>
      </details>

      <!-- Rule debugger with model selection & human-readable step trace -->
      <details>
        <summary>调试规则</summary>
        <p class="t-sm t-2">
          用当前草稿测试助手会选哪个工具，不查询业务数据，也不保存修改。使用模型调试会发送规则草稿和示例问题。
        </p>
        <div class="debug-controls mt-3">
          <ModelPicker v-model="testModelId" local-label="仅本地兜底" :disabled="!!busy" />
          <select v-model="previousTool" class="select" aria-label="上轮工具" :disabled="!!busy">
            <option v-for="opt in previousToolOptions" :key="opt.code" :value="opt.code">
              {{ opt.label }}
            </option>
          </select>
          <input
            v-model="question"
            class="input flex-1"
            aria-label="示例问题"
            placeholder="输入示例问题，如：张三有哪些逾期待办？"
            maxlength="500"
            :readonly="!!busy"
          />
          <button type="button" class="btn btn-primary" :disabled="!canPreview" @click="run('preview')">
            {{ busy === 'preview' ? '调试中…' : '测试识别链路' }}
          </button>
        </div>

        <div v-if="result" class="feedback trace-box" role="status">
          <div class="row">
            <strong v-if="result.tool">最终选用：{{ result.label }}（{{ result.tool }}）</strong>
            <strong v-else>{{ result.label }}</strong>
            <span
              class="tag"
              :class="result.planned ? 'tag-success' : (previewFailure ? 'tag-warning' : 'tag-default')"
            >
              <template v-if="result.planned">
                AI 决策{{ result.model_label ? ' · ' + result.model_label : '' }}
              </template>
              <template v-else-if="previewFailure">
                {{ previewFailure.degraded ? '异常已降级' : '决策失败' }}
              </template>
              <template v-else>站内兜底</template>
            </span>
            <span v-if="result.protocol" class="tag tag-default">
              {{ protocolLabel(result.protocol) }}
            </span>
          </div>

          <div v-if="previewFailure" class="trace-alert mt-2" role="alert">
            <strong>{{ previewFailure.degraded ? '模型决策异常（已降级）：' : '模型决策失败：' }}</strong>
            <span>{{ previewFailure.reason }}</span>
            <span v-if="previewFailure.degraded && previewFailure.fallbackText">
              。已改用 {{ previewFailure.fallbackText }}（未查询业务数据）。
            </span>
            <span v-else-if="!previewFailure.degraded">
              （尚未查询站内记录）
            </span>
            <div v-if="previewFailure.suggestion" class="t-xs mt-1">
              处理建议：{{ previewFailure.suggestion }}
            </div>
            <div v-if="previewFailure.reference" class="t-xs mt-1">
              排查编号：<code>{{ previewFailure.reference }}</code>
            </div>
          </div>

          <p v-if="result.notice" class="t-sm t-2 mt-2">{{ result.notice }}</p>

          <ul v-if="previewCalls.length" class="trace-calls">
            <li v-for="(call, idx) in previewCalls" :key="idx">
              <code>{{ call.tool }}</code>
              <span v-if="call.label">（{{ call.label }}）</span>
              <span v-if="formatArgs(call.args)" class="t-2"> · 参数：{{ formatArgs(call.args) }}</span>
            </li>
          </ul>

          <ol v-if="result.steps?.length" class="trace-steps">
            <li v-for="(step, idx) in result.steps" :key="idx">
              <strong>{{ step.stage }}：</strong>{{ step.detail }}
            </li>
          </ol>

          <details v-if="result.raw_plan || result.args || result.rejected_reason || result.local_fallback" class="raw-diag">
            <summary class="t-xs t-3">查看技术诊断详情</summary>
            <div class="t-xs mt-2">
              <div v-if="result.local_fallback">
                本地兜底：<code>{{ result.local_fallback.tool || '无' }}</code>（{{ result.local_fallback.label }}）
              </div>
              <div v-if="result.rejected_reason" class="t-error mt-1">
                拒绝原因：{{ result.rejected_reason }}
              </div>
              <pre v-if="result.args && !result.raw_plan" class="mt-2">{{ JSON.stringify(result.args, null, 2) }}</pre>
              <pre v-if="result.raw_plan" class="mt-2">{{ JSON.stringify(result.raw_plan, null, 2) }}</pre>
            </div>
          </details>
        </div>
      </details>

      <details>
        <summary>历史版本 <span class="t-xs t-2">{{ saved.history.length }} 条</span></summary>
        <p v-if="!saved.history.length" class="t-sm t-2">保存或恢复默认后，这里会显示版本记录。</p>
        <ul v-else>
          <li v-for="row in saved.history" :key="row.version" class="row t-sm">
            <time :datetime="row.changed_at" class="t-num">{{ formatDateTime(row.changed_at) }}</time>
            <span>{{ row.actor }}</span>
            <span class="t-2">{{ row.action === 'reset' ? '恢复默认' : '保存规则' }}</span>
            <span v-if="row.version === saved.version" class="tag tag-success">当前版本</span>
            <button type="button" class="btn btn-sm push" :disabled="!!busy" @click="viewing = row">查看版本</button>
          </li>
        </ul>
      </details>

      <AppModal :open="!!viewing" title="查看历史版本" width="800px" @close="viewing = null">
        <template v-if="viewing">
          <p class="t-sm t-2">{{ formatDateTime(viewing.changed_at) }} · {{ viewing.actor }}</p>
          <div v-for="(name, key) in fields" :key="key" class="mt-4">
            <strong>{{ name }} · {{ key }}.md</strong>
            <pre class="mt-2">{{ viewing[key] }}</pre>
          </div>
        </template>
        <template #footer>
          <span class="t-sm t-2">带入后需保存才会生效</span>
          <button type="button" class="btn" @click="viewing = null">关闭</button>
          <button type="button" class="btn btn-primary" :disabled="blocked" @click="restoreRevision">带入编辑器</button>
        </template>
      </AppModal>
    </template>
  </section>
</template>

<style scoped>
.rules { overflow-wrap: anywhere; }
.row { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; }
.push { margin-left: auto; }
.snippet-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.editors { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); gap: var(--sp-4); }
.editors textarea { height: clamp(16rem, 42vh, 32rem); display: block; line-height: 1.75; }
.feedback, pre {
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  background: var(--bg-page);
  border-radius: var(--radius);
}
.feedback { margin-top: var(--sp-3); }
.problem { color: var(--error-text); background: var(--error-bg); }
pre { white-space: pre-wrap; font-family: var(--font-mono, monospace); font-size: var(--fs-xs); }
details { border-top: 1px solid var(--border); margin-top: var(--sp-4); }
summary { cursor: pointer; font-weight: 600; padding-top: var(--sp-4); }
summary span { margin-left: var(--sp-2); font-weight: 400; }
details[open] summary { margin-bottom: var(--sp-3); }
li { padding: var(--sp-2) 0; border-bottom: 1px solid var(--border-2); }
.select { width: auto; }
.debug-controls { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; }
.flex-1 { flex: 1 1 220px; min-width: 180px; }
.catalog-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: var(--sp-3); }
.catalog-card { padding: var(--sp-3); background: var(--bg-page); border-radius: var(--radius); border: 1px solid var(--border-2); }
.catalog-card h4 { margin: 0 0 var(--sp-2); font-size: var(--fs-sm); }
.catalog-tags { display: flex; flex-wrap: wrap; gap: 6px; font-size: var(--fs-xs); }
.catalog-chip { overflow-wrap: anywhere; padding: 2px 6px; background: var(--bg-card); border: 1px solid var(--border); border-radius: var(--radius-sm); }
.mr-2 { margin-right: 8px; display: inline-block; }
.trace-alert {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: var(--fs-xs);
  line-height: 1.6;
}
.trace-calls { margin: var(--sp-2) 0 0; padding-left: 1.2em; display: flex; flex-direction: column; gap: 4px; font-size: var(--fs-xs); }
.trace-calls li { padding: 2px 0; border-bottom: 0; }
.trace-steps { margin: var(--sp-2) 0 0; padding-left: 1.35em; display: flex; flex-direction: column; gap: 4px; font-size: var(--fs-xs); }
.trace-steps li { padding: 2px 0; border-bottom: 0; }
.raw-diag { margin-top: var(--sp-2); border-top: 1px dashed var(--border); }
.raw-diag summary { padding-top: var(--sp-2); font-weight: 400; }
@media (max-width: 820px) {
  .editors { grid-template-columns: 1fr; }
}
</style>
