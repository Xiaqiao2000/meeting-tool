<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import type {
  WritingCitation,
  WritingGeneratePayload,
  WritingGenerateResponse,
  WritingOutlineGroup,
  WritingPeriod,
  WritingScene,
  WritingScope,
  WritingSection,
  WritingStyle
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { copyText as copyToClipboard } from '@/utils/clipboard'
import { useModelPreferences } from '@/utils/modelPreferences'
import {
  buildSummaryMarkdown,
  buildWritingBodyText,
  countOutlineGroupItems,
  formatDateRangeLabel,
  isBriefDuplicateOfSection
} from '@/utils/structuredText'
import { writingWarnings } from '@/utils/writingOrigin'
import AiMark from './AiMark.vue'
import AiWritingStatus from './AiWritingStatus.vue'
import AppModal from './AppModal.vue'
import ModelPicker from './ModelPicker.vue'
import PagedWritingSources from '@/components/PagedWritingSources.vue'
import WritingOverview from './WritingOverview.vue'
import WritingNotice from './WritingNotice.vue'

const props = withDefaults(
  defineProps<{
    scene: WritingScene
    buttonLabel: string
    modalTitle?: string
    scope?: WritingScope
    projectId?: number | null
    meetingId?: number | null
    eventId?: number | null
    startDate?: string | null
    endDate?: string | null
    period?: WritingPeriod
    style?: WritingStyle
    filters?: Record<string, string>
    contextReady?: boolean
    disabledReason?: string
    note?: string
    buttonClass?: string
    screenScale?: boolean
    embedded?: boolean
    applyLabel?: string
  }>(),
  {
    modalTitle: '',
    style: 'brief',
    contextReady: true,
    disabledReason: '',
    note: '',
    buttonClass: '',
    screenScale: false,
    applyLabel: ''
  }
)

const store = useAppStore()
const emit = defineEmits<{
  visibility: [open: boolean]
  navigate: []
  apply: [doc: WritingGenerateResponse, done: () => void]
}>()
const router = useRouter()
const { config, load, effectiveModelId, isUnavailable, modelLabel } = useModelPreferences()

const modelId = ref('')
const modalOpen = ref(false)
watch(modalOpen, value => emit('visibility', value))
const showModelBar = ref(false)
const loading = ref(false)
const elapsedSeconds = ref(0)
const requestModel = ref('')
const errorMsg = ref('')
const doc = ref<WritingGenerateResponse | null>(null)
const expandedGroups = ref<Set<number>>(new Set())

let unmounted = false
let abortCtrl: AbortController | null = null
let requestSeq = 0
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const modelUnavailable = computed(() => Boolean(config.value && isUnavailable(modelId.value)))
const useLocal = computed(() => effectiveModelId(modelId.value) === 'local')
const resolvedModalTitle = computed(() => props.modalTitle || props.buttonLabel)
const previewWarnings = computed(() => writingWarnings(doc.value))

const dateRangeLabel = computed(() =>
  doc.value ? formatDateRangeLabel(doc.value.start_date, doc.value.end_date, doc.value.as_of) : ''
)

const outlineGroups = computed<WritingOutlineGroup[]>(() => {
  const list = doc.value?.outline
  return Array.isArray(list) ? list.filter((g) => Boolean(g && g.title)) : []
})

const hasOutline = computed(() => outlineGroups.value.length > 0)
const briefText = computed(() => (typeof doc.value?.brief === 'string' ? doc.value.brief.trim() : ''))

// When outline is empty, deduplicate brief against overview section so the same text never appears twice.
const fallbackSections = computed<WritingSection[]>(() => {
  const sections = doc.value?.sections || []
  if (!briefText.value) return sections
  return sections.filter(
    (sec) => !(sec.key === 'overview' && isBriefDuplicateOfSection(briefText.value, sec.text || ''))
  )
})

const allExpanded = computed(() => {
  if (!outlineGroups.value.length) return false
  return outlineGroups.value.every((_, idx) => expandedGroups.value.has(idx))
})

const identitySignature = computed(() => {
  const u = store.state.user
  return u ? `${u.id}:${u.role}:${u.active ? 1 : 0}` : ''
})

const entitySignature = computed(() =>
  JSON.stringify([
    props.scene,
    props.scope || '',
    props.projectId || '',
    props.meetingId || '',
    props.eventId || '',
    props.startDate || '',
    props.endDate || '',
    props.period || '',
    Object.entries(props.filters || {}).sort(([a], [b]) => a.localeCompare(b))
  ])
)

// Do NOT block clicking when preferred model is unavailable: clicking opens the modal so the user can switch models and retry.
const canTrigger = computed(() => {
  if (!store.state.user || store.isPending.value) return false
  if (!props.contextReady) return false
  return true
})

function stopElapsedTimer() {
  if (elapsedTimer) {
    clearInterval(elapsedTimer)
    elapsedTimer = null
  }
  elapsedSeconds.value = 0
}

function startElapsedTimer() {
  stopElapsedTimer()
  elapsedTimer = setInterval(() => {
    elapsedSeconds.value += 1
  }, 1000)
}

function cancelInFlight() {
  requestSeq += 1
  if (abortCtrl) {
    abortCtrl.abort()
    abortCtrl = null
  }
  loading.value = false
  stopElapsedTimer()
}

function clearResultState() {
  cancelInFlight()
  modalOpen.value = false
  showModelBar.value = false
  doc.value = null
  errorMsg.value = ''
  expandedGroups.value = new Set()
}

function closeModal() {
  clearResultState()
}

function initOutlineExpansion(groups: WritingOutlineGroup[]) {
  const next = new Set<number>()
  if (!groups.length || doc.value?.analysis?.length) {
    expandedGroups.value = next
    return
  }
  groups.forEach((g, idx) => {
    if (g.urgent || groups.length <= 2) next.add(idx)
  })
  if (next.size === 0) {
    next.add(0)
  }
  expandedGroups.value = next
}

function toggleGroup(idx: number) {
  const next = new Set(expandedGroups.value)
  if (next.has(idx)) next.delete(idx)
  else next.add(idx)
  expandedGroups.value = next
}

function toggleExpandAll() {
  if (allExpanded.value) {
    expandedGroups.value = new Set()
  } else {
    expandedGroups.value = new Set(outlineGroups.value.map((_, idx) => idx))
  }
}

watch(identitySignature, (next, prev) => {
  if (next !== prev) {
    modelId.value = ''
    clearResultState()
  }
})

watch(entitySignature, (next, prev) => {
  if (next !== prev) {
    clearResultState()
  }
})

watch(
  () => props.contextReady,
  (ready) => {
    if (!ready) {
      clearResultState()
    }
  }
)

function onUnauthorized() {
  modelId.value = ''
  clearResultState()
}

onMounted(() => {
  unmounted = false
  window.addEventListener(sessionUnauthorizedEvent, onUnauthorized)
  void load()
})

onBeforeUnmount(() => {
  unmounted = true
  window.removeEventListener(sessionUnauthorizedEvent, onUnauthorized)
  clearResultState()
})

function buildPayload(): WritingGeneratePayload {
  const payload: WritingGeneratePayload = {
    scene: props.scene,
    layout: ['project', 'analytics', 'screen', 'todos'].includes(props.scene) ? 'projects' : undefined,
    model_id: effectiveModelId(modelId.value),
    style: props.style,
    action: 'generate'
  }
  if (props.scope) payload.scope = props.scope
  if (props.projectId && props.projectId > 0) payload.project_id = props.projectId
  if (props.meetingId && props.meetingId > 0) payload.meeting_id = props.meetingId
  if (props.eventId && props.eventId > 0) payload.event_id = props.eventId
  if (props.startDate && props.endDate) {
    payload.start_date = props.startDate
    payload.end_date = props.endDate
  }
  if (props.period) payload.period = props.period
  if ((props.scene === 'todos' || props.scene === 'screen') && props.filters) {
    payload.filters = { ...props.filters }
  }
  return payload
}

async function triggerGenerate(openImmediately = false) {
  if (loading.value || unmounted) return
  if (!store.state.user || store.isPending.value) return
  if (!props.contextReady) {
    if (props.disabledReason) store.toast(props.disabledReason, 'info')
    return
  }

  // Lock state and capture identity/context BEFORE any async await (including load()).
  cancelInFlight()
  const seq = ++requestSeq
  const guardIdentity = identitySignature.value
  const guardEntity = entitySignature.value
  const ctrl = new AbortController()
  abortCtrl = ctrl

  loading.value = true
  errorMsg.value = ''
  // Clear previous result so a failed retry never leaves stale content on screen.
  doc.value = null
  expandedGroups.value = new Set()
  if (openImmediately) {
    modalOpen.value = true
  }
  startElapsedTimer()

  try {
    if (!config.value) {
      await load()
    }
    if (
      unmounted ||
      ctrl.signal.aborted ||
      seq !== requestSeq ||
      identitySignature.value !== guardIdentity ||
      entitySignature.value !== guardEntity ||
      !props.contextReady
    ) {
      return
    }

    if (config.value && isUnavailable(modelId.value)) {
      showModelBar.value = true
      errorMsg.value = '当前所选模型已停用，请切换到可用模型或「按记录整理」，再点「使用所选模型生成」。'
      modalOpen.value = true
      return
    }

    const payload = buildPayload()
    requestModel.value = modelLabel(payload.model_id)

    const res = await api.generateWritingPreview(payload, ctrl.signal)
    if (
      unmounted ||
      ctrl.signal.aborted ||
      seq !== requestSeq ||
      identitySignature.value !== guardIdentity ||
      entitySignature.value !== guardEntity ||
      !props.contextReady
    ) {
      return
    }
    doc.value = res
    initOutlineExpansion(Array.isArray(res.outline) ? res.outline.filter(Boolean) : [])
    showModelBar.value = false
    modalOpen.value = true
  } catch (err) {
    if (unmounted || ctrl.signal.aborted || seq !== requestSeq) return
    if (err instanceof ApiError && err.status === 409) void load(true)
    if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
      clearResultState()
      store.toast(err.message || '当前账号无权查看该范围的摘要', 'error')
      return
    }
    doc.value = null
    expandedGroups.value = new Set()
    const msg =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '生成失败，请稍后重试'
    errorMsg.value = msg
    showModelBar.value = true
    modalOpen.value = true
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      stopElapsedTimer()
      if (abortCtrl === ctrl) abortCtrl = null
    }
  }
}

async function handleCopyAll(bodyOnly = false) {
  const current = doc.value
  if (!current || loading.value) return
  const seq = requestSeq
  try {
    await api.verifyWritingViewer(store.state.user)
    if (unmounted || seq !== requestSeq || doc.value !== current) return
  } catch {
    if (unmounted || seq !== requestSeq) return
    clearResultState()
    store.toast('当前账号或权限已变化，已清空原结果，请刷新重试。', 'error')
    return
  }
  const text = bodyOnly && current.analysis?.length
    ? buildWritingBodyText({ title: current.brief || current.title, sections: current.analysis })
    : buildSummaryMarkdown(current)
  const ok = await copyToClipboard(text)
  const label = bodyOnly ? '已复制要点' : '已复制完整内容（含折叠项）'
  store.toast(ok ? label : '复制失败，请手动选中复制', ok ? 'success' : 'error')
}

function openInternalRoute(routePath: string) {
  if (!routePath || !routePath.startsWith('/') || routePath.startsWith('//')) return
  clearResultState()
  emit('navigate')
  void router.push(routePath)
}

function openCitation(item: WritingCitation) {
  openInternalRoute(item.route)
}

function flagTagClass(flag: string): string {
  if (flag.includes('逾期') || flag.includes('严重') || flag.includes('失败')) return 'tag-error'
  if (flag.includes('阻塞') || flag.includes('临期') || flag.includes('风险') || flag.includes('待确认')) return 'tag-warning'
  return 'tag-default'
}
</script>

<template>
  <span v-if="!embedded || !modalOpen" class="ai-summary-trigger">
    <button
      type="button"
      class="btn btn-sm ai-summary-btn"
      :class="buttonClass"
      :disabled="loading || !canTrigger"
      :title="!canTrigger && disabledReason ? disabledReason : ''"
      @click="triggerGenerate(true)"
    >
      <AiMark :busy="loading" :local="useLocal" />
      <span>{{ loading ? `生成中（${elapsedSeconds}s）…` : buttonLabel }}</span>
    </button>
    <button
      v-if="loading && !modalOpen"
      type="button"
      class="btn btn-sm btn-ghost ai-summary-cancel"
      @click="cancelInFlight"
    >
      取消
    </button>
  </span>

  <component
    :is="embedded ? 'section' : AppModal"
    v-if="!embedded || modalOpen"
    :open="modalOpen"
    :title="embedded ? '' : resolvedModalTitle"
    :width="embedded ? undefined : '820px'"
    :screen-scale="screenScale || undefined"
    @close="closeModal"
  >
    <div class="asm-body">
      <!-- 精简顶栏：短状态 + 实际模型 + 单次日期 + 次级模型/重试入口 -->
      <div class="asm-top-bar">
        <div class="asm-status-wrap">
          <AiWritingStatus
            :result="doc"
            :busy="loading"
            :elapsed="elapsedSeconds"
            activity="正在整理"
            :local="useLocal"
            :busy-model="requestModel"
          />
          <span v-if="dateRangeLabel" class="t-xs t-3 t-num">{{ dateRangeLabel }}</span>
        </div>

        <div class="asm-top-actions">
          <button v-if="embedded && !loading" type="button" class="btn btn-sm" @click="closeModal">返回交接资料</button>
          <button v-if="embedded && doc" type="button" class="btn btn-sm btn-primary" :disabled="loading" @click="handleCopyAll(!!doc.analysis?.length)">
            {{ doc.analysis?.length ? '复制要点' : '复制全文' }}
          </button>
          <button
            v-if="loading"
            type="button"
            class="btn btn-sm"
            @click="closeModal"
          >
            取消
          </button>
          <template v-else>
            <button
              v-if="!modelUnavailable"
              type="button"
              class="btn btn-sm btn-ghost"
              :aria-expanded="showModelBar"
              @click="showModelBar = !showModelBar"
            >
              {{ showModelBar ? '收起模型' : '切换模型' }}
            </button>
            <button
              v-if="!showModelBar && !modelUnavailable && !errorMsg"
              type="button"
              class="btn btn-sm"
              :disabled="!canTrigger"
              @click="triggerGenerate(true)"
            >
              重新生成
            </button>
          </template>
        </div>
      </div>

      <!-- 次级模型切换栏（默认收起，模型停用或用户主动展开时显示） -->
      <div v-if="showModelBar || modelUnavailable" class="asm-secondary-bar">
        <ModelPicker v-model="modelId" :disabled="loading" />
        <button
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="loading || !canTrigger || modelUnavailable"
          @click="triggerGenerate(true)"
        >
          使用所选模型生成
        </button>
        <span v-if="doc?.template_name || doc?.template_version" class="t-xs t-3 asm-template-tag">
          {{ doc.template_name || '标准模板' }}{{ doc.template_version ? ` · ${doc.template_version}` : '' }}
        </span>
      </div>

      <div v-if="note" class="asm-callout asm-callout-info t-xs">
        {{ note }}
      </div>

      <div v-if="errorMsg" class="asm-callout asm-callout-error" role="alert">
        <WritingNotice :text="errorMsg" />
        <button
          v-if="!modelUnavailable && !showModelBar"
          type="button"
          class="btn btn-sm"
          :disabled="loading || !canTrigger"
          @click="triggerGenerate(true)"
        >
          重试
        </button>
      </div>

      <div v-if="loading && !doc" class="asm-loading t-sm t-2" role="status">
        正在基于当前权限内的站内记录生成结果，已等待 <span class="t-num">{{ elapsedSeconds }}</span> 秒…
      </div>

      <template v-if="doc">
        <div v-if="previewWarnings.length" class="asm-warnings">
          <WritingNotice
            v-for="(w, idx) in previewWarnings"
            :key="idx"
            class="asm-warning-item"
            :text="w"
          />
        </div>

        <!-- 首屏优先：核心要点 -->
        <div v-if="briefText" class="asm-brief" :class="{ 'has-analysis': doc.analysis?.length }">
          <div v-if="!doc.analysis?.length" class="asm-brief-label t-xs">核心要点</div>
          <p class="asm-brief-text">{{ briefText }}</p>
        </div>

        <WritingOverview v-if="doc.analysis?.length" :sections="doc.analysis" class="asm-analysis" />
        <div v-if="doc.analysis?.length && doc.suggestions?.length" class="asm-questions">
          <strong>{{ scene === 'handover' ? '接手前建议确认' : meetingId ? '会上建议追问' : '建议核对' }}</strong>
          <ul>
            <li v-for="(item, idx) in doc.suggestions" :key="idx">{{ item }}</li>
          </ul>
        </div>

        <!-- 首屏优先：分级任务明细（项目 → 里程碑/事件 → 单行事项） -->
        <div v-if="hasOutline" class="asm-outline">
          <div class="asm-outline-hd">
            <span v-if="doc.analysis?.length" class="t-sm t-2">原始记录与依据</span>
            <span v-else class="t-xs t-2">
              共 <strong class="t-num">{{ outlineGroups.length }}</strong> 组（重点组默认展开，复制全文含折叠项）
            </span>
            <button
              v-if="outlineGroups.length > 1"
              type="button"
              class="asm-text-btn"
              @click="toggleExpandAll"
            >
              {{ allExpanded ? '收起全部' : '展开全部' }}
            </button>
          </div>

          <div
            v-for="(group, gIdx) in outlineGroups"
            :key="`${group.title}-${gIdx}`"
            class="asm-group"
            :class="{ 'is-urgent': group.urgent, 'is-open': expandedGroups.has(gIdx) }"
          >
            <button
              type="button"
              class="asm-group-head"
              :aria-expanded="expandedGroups.has(gIdx)"
              @click="toggleGroup(gIdx)"
            >
              <span class="asm-group-chevron" aria-hidden="true">
                {{ expandedGroups.has(gIdx) ? '▾' : '▸' }}
              </span>
              <span class="asm-group-title">{{ group.title }}</span>
              <span v-if="group.urgent" class="tag tag-error">重点关注</span>
              <span class="tag tag-default t-num asm-group-count">
                {{ countOutlineGroupItems(group) }} 项
              </span>
            </button>

            <div v-if="expandedGroups.has(gIdx)" class="asm-group-body">
              <div
                v-for="(stage, sIdx) in group.stages"
                :key="`${stage.title}-${sIdx}`"
                class="asm-stage"
              >
                <div v-if="stage.title" class="asm-stage-title">{{ stage.title }}</div>
                <ul class="asm-item-list">
                  <li
                    v-for="(item, iIdx) in stage.items"
                    :key="`${item.title}-${iIdx}`"
                    class="asm-item-row"
                  >
                    <div class="asm-item-main">
                      <span class="asm-item-title">{{ item.title }}</span>
                      <span v-if="item.owner" class="asm-item-meta t-xs t-2">{{ item.owner }}</span>
                      <span v-if="item.due_date" class="asm-item-meta t-xs t-3 t-num">{{ item.due_date }}</span>
                      <span v-if="item.status" class="tag tag-default">{{ item.status }}</span>
                      <span
                        v-for="(flag, fIdx) in item.flags || []"
                        :key="fIdx"
                        class="tag"
                        :class="flagTagClass(flag)"
                      >
                        {{ flag }}
                      </span>
                      <button
                        v-if="item.route && item.route.startsWith('/')"
                        type="button"
                        class="asm-item-link"
                        @click="openInternalRoute(item.route)"
                      >
                        查看
                      </button>
                    </div>
                    <details
                      v-if="item.detail && (item.detail.length > 120 || item.detail.split('\n').length > 3)"
                      class="asm-long-detail t-xs"
                    >
                      <summary>查看详情</summary>
                      <p class="asm-item-detail t-2">{{ item.detail }}</p>
                    </details>
                    <p v-else-if="item.detail" class="asm-item-detail t-xs t-2">{{ item.detail }}</p>
                  </li>
                </ul>
              </div>
            </div>
          </div>
        </div>

        <!-- outline 为空时回退 sections 只读层级展示（已去重 brief） -->
        <WritingOverview v-else-if="fallbackSections.length && !doc.analysis?.length" :sections="fallbackSections" />

        <!-- 次级折叠区：统计详情、建议与来源默认收起，保持首屏清爽 -->
        <div
          v-if="doc.metrics?.length || doc.suggestions?.length || doc.citations?.length"
          class="asm-collapsibles"
        >
          <details v-if="doc.metrics?.length" class="asm-details">
            <summary class="asm-details-summary">
              <span>统计详情</span>
              <span class="t-xs t-3 t-num">{{ doc.metrics.length }} 项指标</span>
            </summary>
            <div class="asm-details-body">
              <div class="asm-metrics">
                <div v-for="m in doc.metrics" :key="m.key" class="asm-metric-chip">
                  <span class="t-xs t-3">{{ m.label }}</span>
                  <strong class="t-sm t-num">{{ m.value }}</strong>
                </div>
              </div>
            </div>
          </details>

          <details v-if="!doc.analysis?.length && doc.suggestions?.length" class="asm-details">
            <summary class="asm-details-summary">
              <span>建议与下一步</span>
              <span class="t-xs t-3 t-num">{{ doc.suggestions.length }} 条</span>
            </summary>
            <div class="asm-details-body">
              <ul class="asm-suggestion-list t-xs t-2">
                <li v-for="(sug, i) in doc.suggestions" :key="i">{{ sug }}</li>
              </ul>
            </div>
          </details>

          <details v-if="doc.citations?.length" class="asm-details">
            <summary class="asm-details-summary">
              <span>来源核对</span>
              <span class="t-xs t-3 t-num">{{ doc.citations.length }} 条</span>
            </summary>
            <div class="asm-details-body">
              <PagedWritingSources v-slot="{ items }" :sources="doc.citations">
                <ul class="asm-citation-list">
                  <li v-for="(cit, i) in items" :key="i" class="asm-citation-item">
                    <div class="asm-citation-main">
                      <span class="t-xs asm-citation-title">{{ cit.title }}</span>
                      <span v-if="cit.subtitle" class="t-xs t-3">{{ cit.subtitle }}</span>
                    </div>
                    <button
                      v-if="cit.route && cit.route.startsWith('/')"
                      type="button"
                      class="asm-item-link"
                      @click="openCitation(cit)"
                    >
                      查看来源
                    </button>
                  </li>
                </ul>
              </PagedWritingSources>
            </div>
          </details>
        </div>
      </template>
    </div>

    <template v-if="!embedded" #footer>
      <span class="t-xs t-3 asm-footer-tip">关闭后不保存，数字与排期以站内记录为准</span>
      <button v-if="doc?.analysis?.length" type="button" class="btn" :disabled="loading" @click="handleCopyAll(true)">
        复制要点
      </button>
      <button
        v-if="doc"
        type="button"
        class="btn"
        :disabled="loading"
        @click="handleCopyAll()"
      >
        复制全文
      </button>
      <button
        v-if="doc && applyLabel"
        type="button"
        class="btn btn-primary"
        :disabled="loading"
        @click="emit('apply', JSON.parse(JSON.stringify(doc)), closeModal)"
      >
        {{ applyLabel }}
      </button>
      <button type="button" class="btn" :class="{ 'btn-primary': !doc || !applyLabel }" @click="closeModal">关闭</button>
    </template>
  </component>
</template>

<style scoped>
.ai-summary-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.ai-summary-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active, var(--primary));
  font-weight: 500;
  white-space: nowrap;
}

.ai-summary-btn:hover:not(:disabled) {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}

.asm-brief.has-analysis {
  background: none;
  border: 0;
  border-bottom: 1px solid var(--border-2);
  padding: 0 0 10px;
  border-radius: 0;
}
.asm-brief.has-analysis .asm-brief-text { color: var(--text-2); font-size: var(--fs-sm); }
.asm-analysis :deep(section + section) { margin-top: 16px; }
.asm-questions {
  border-top: 1px solid var(--border-2);
  padding-top: 10px;
  font-size: var(--fs-sm);
  line-height: 1.8;
  color: var(--text-2);
}
.asm-questions ul { padding-left: 20px; margin: 4px 0; list-style: disc; }

.asm-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  overflow-x: hidden;
}

.asm-top-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-2);
}

.asm-status-wrap,
.asm-top-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  min-width: 0;
}

.asm-secondary-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}

.asm-template-tag {
  margin-left: auto;
}

.asm-callout {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border-radius: var(--radius);
  line-height: 1.55;
}

.asm-callout-info {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--text-1);
}

.asm-callout-error {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-sm);
}

.asm-loading {
  padding: 20px 12px;
  text-align: center;
  background: var(--bg-page);
  border-radius: var(--radius);
}

.asm-warnings {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.asm-brief {
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
}

.asm-brief-label {
  font-weight: 600;
  color: var(--primary-active, var(--primary));
  margin-bottom: 4px;
}

.asm-brief-text {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.65;
  color: var(--text-1);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.asm-outline {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.asm-outline-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.asm-text-btn {
  appearance: none;
  border: 0;
  background: transparent;
  padding: 2px 6px;
  border-radius: var(--radius-sm);
  color: var(--primary-active, var(--primary));
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
}

.asm-text-btn:hover {
  background: var(--primary-bg);
}

.asm-group {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  overflow: hidden;
  min-width: 0;
}

.asm-group.is-urgent {
  border-color: var(--error-border, var(--warning-border));
}

.asm-group-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border: 0;
  background: var(--bg-page);
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
  min-width: 0;
}

.asm-group.is-open .asm-group-head {
  border-bottom: 1px solid var(--border-2);
}

.asm-group-chevron {
  width: 14px;
  color: var(--text-2);
  flex-shrink: 0;
}

.asm-group-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  min-width: 0;
  overflow-wrap: anywhere;
}

.asm-group-count {
  margin-left: auto;
  flex-shrink: 0;
}

.asm-group-body {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.asm-stage {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.asm-stage-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--primary-active, var(--primary));
  padding-left: 2px;
  overflow-wrap: anywhere;
}

.asm-item-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.asm-item-row {
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  min-width: 0;
}

.asm-item-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
}

.asm-item-title {
  font-size: var(--fs-sm);
  color: var(--text-1);
  font-weight: 500;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.asm-item-meta {
  white-space: nowrap;
}

.asm-item-link {
  appearance: none;
  border: 0;
  background: transparent;
  margin-left: auto;
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--primary-active, var(--primary));
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.asm-item-link:hover {
  background: var(--primary-bg);
  color: var(--primary);
}

.asm-item-link:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 1px;
}

.asm-long-detail > summary {
  width: fit-content;
  margin-top: 4px;
  cursor: pointer;
  color: var(--primary);
}

.asm-item-detail {
  margin: 4px 0 0;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.asm-collapsibles {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.asm-details {
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-page);
  overflow: hidden;
}

.asm-details-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 12px;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  cursor: pointer;
  user-select: none;
  list-style: none;
}

.asm-details-summary::-webkit-details-marker {
  display: none;
}

.asm-details-summary::before {
  content: '▸';
  margin-right: 4px;
  color: var(--text-3);
}

.asm-details[open] > .asm-details-summary::before {
  content: '▾';
}

.asm-details-summary > span:first-child {
  margin-right: auto;
}

.asm-details-body {
  padding: 8px 12px 10px;
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}

.asm-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.asm-metric-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 3px 9px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
}

.asm-suggestion-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.asm-citation-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.asm-citation-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.asm-citation-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.asm-citation-title {
  font-weight: 500;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.asm-footer-tip {
  margin-right: auto;
}
</style>
