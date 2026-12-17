<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import type {
  WritingSettingsResponse,
  WritingSettingsScene,
  WritingSettingsSchedule
} from '@/api/types'
import ModelConnections from './ModelConnections.vue'
import AssistantRulesPanel from './AssistantRulesPanel.vue'
import { useAppStore } from '@/stores/app'

const props = withDefaults(defineProps<{ initialSubTab?: 'connections' | 'writing' | 'rules' }>(), {
  initialSubTab: 'connections'
})
const store = useAppStore()
const activeSubTab = ref<'connections' | 'writing' | 'rules'>(
  store.isManager.value ? props.initialSubTab : 'connections'
)
const rulesPanelRef = ref<InstanceType<typeof AssistantRulesPanel> | null>(null)
const accessError = ref('')
const lifetime = new AbortController()
const signal = lifetime.signal

function switchSubTab(target: 'connections' | 'writing' | 'rules') {
  if (target === activeSubTab.value || !store.isManager.value) return
  if (activeSubTab.value === 'rules' && rulesPanelRef.value && !rulesPanelRef.value.confirmLeave()) {
    return
  }
  activeSubTab.value = target
}

// ==================== AI 写作场景与定时任务设置 ====================
const HHMM_RE = /^([01]\d|2[0-3]):[0-5]\d$/

const writingSaved = ref<WritingSettingsResponse | null>(null)
const writingScenes = ref<WritingSettingsScene[]>([])
const writingSchedules = ref<WritingSettingsSchedule[]>([])
const writingBusy = ref<'load' | 'save' | null>(null)
const writingError = ref('')
const writingConflict = ref(false)
const writingConflictMsg = ref('')

let writingAbort: AbortController | null = null
let writingReqSeq = 0

function normalizeHhMm(raw: string | null | undefined): string {
  const trimmed = (raw || '').trim()
  if (!trimmed) return ''
  if (/^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(trimmed)) {
    return trimmed.slice(0, 5)
  }
  const singleHour = /^(\d):([0-5]\d)(?::[0-5]\d)?$/.exec(trimmed)
  if (singleHour) {
    return `0${singleHour[1]}:${singleHour[2]}`
  }
  return trimmed
}

function isValidHhMm(val: string): boolean {
  return HHMM_RE.test(normalizeHhMm(val))
}

function scheduleTimingMeta(key: string): { text: string; cls: string } {
  switch (key) {
    case 'daily':
      return { text: '每日', cls: 'tag-processing' }
    case 'weekly':
      return { text: '每周五', cls: 'tag-processing' }
    case 'monthly':
      return { text: '月末', cls: 'tag-processing' }
    case 'quarterly':
      return { text: '季末', cls: 'tag-processing' }
    case 'yearly':
      return { text: '年末', cls: 'tag-processing' }
    case 'before_meeting':
    case 'after_meeting':
    case 'after_remediation':
      return { text: '事件触发 / 基准时间', cls: 'tag-warning' }
    default:
      return { text: '北京时间', cls: 'tag-default' }
  }
}

const enabledSceneCount = computed(() => writingScenes.value.filter((s) => s.enabled).length)
const enabledScheduleCount = computed(() => writingSchedules.value.filter((s) => s.enabled).length)
const hasInvalidScheduleTime = computed(() =>
  writingSchedules.value.some((s) => !isValidHhMm(s.time))
)

const writingDirty = computed(() => {
  const base = writingSaved.value
  if (!base) return false
  if (writingScenes.value.length !== base.scenes.length) return true
  for (let i = 0; i < writingScenes.value.length; i += 1) {
    const cur = writingScenes.value[i]
    const orig = base.scenes[i]
    if (!cur || !orig || cur.key !== orig.key || Boolean(cur.enabled) !== Boolean(orig.enabled)) {
      return true
    }
  }
  if (writingSchedules.value.length !== base.schedules.length) return true
  for (let i = 0; i < writingSchedules.value.length; i += 1) {
    const cur = writingSchedules.value[i]
    const orig = base.schedules[i]
    if (
      !cur ||
      !orig ||
      cur.key !== orig.key ||
      Boolean(cur.enabled) !== Boolean(orig.enabled) ||
      normalizeHhMm(cur.time) !== normalizeHhMm(orig.time)
    ) {
      return true
    }
  }
  return false
})

function clearWritingState() {
  writingReqSeq += 1
  if (writingAbort) {
    writingAbort.abort()
    writingAbort = null
  }
  writingBusy.value = null
  writingSaved.value = null
  writingScenes.value = []
  writingSchedules.value = []
  writingError.value = ''
  writingConflict.value = false
  writingConflictMsg.value = ''
}

function applyWritingSettings(data: WritingSettingsResponse) {
  if (
    !data ||
    typeof data !== 'object' ||
    typeof data.version !== 'number' ||
    !Array.isArray(data.scenes) ||
    !Array.isArray(data.schedules)
  ) {
    throw new Error('写作设置返回数据格式异常')
  }
  const nextScenes: WritingSettingsScene[] = data.scenes.map((s) => ({
    key: String(s.key),
    label: String(s.label || s.key),
    enabled: Boolean(s.enabled)
  }))
  const nextSchedules: WritingSettingsSchedule[] = data.schedules.map((s) => ({
    key: String(s.key),
    label: String(s.label || s.key),
    enabled: Boolean(s.enabled),
    time: normalizeHhMm(s.time)
  }))
  writingSaved.value = {
    version: data.version,
    scenes: nextScenes.map((s) => ({ ...s })),
    schedules: nextSchedules.map((s) => ({ ...s }))
  }
  writingScenes.value = nextScenes.map((s) => ({ ...s }))
  writingSchedules.value = nextSchedules.map((s) => ({ ...s }))
  writingConflict.value = false
  writingConflictMsg.value = ''
  writingError.value = ''
}

async function loadWritingSettings() {
  if (accessError.value || !store.isManager.value || writingBusy.value === 'save') return
  const seq = ++writingReqSeq
  if (writingAbort) {
    writingAbort.abort()
  }
  const ctrl = new AbortController()
  writingAbort = ctrl
  writingBusy.value = 'load'
  writingError.value = ''
  try {
    const data = await api.getWritingSettings(ctrl.signal)
    if (ctrl.signal.aborted || signal.aborted || seq !== writingReqSeq) return
    applyWritingSettings(data)
  } catch (reason) {
    if (ctrl.signal.aborted || signal.aborted || seq !== writingReqSeq) return
    if (reason instanceof ApiError && (reason.status === 401 || reason.status === 403)) {
      handleAccessDenied(reason.status)
      return
    }
    writingError.value =
      reason instanceof ApiError
        ? reason.message
        : reason instanceof Error && reason.message
          ? reason.message
          : '读取 AI 写作与定时任务设置失败，请确认网络连接后重试。'
  } finally {
    if (seq === writingReqSeq) {
      writingBusy.value = null
      writingAbort = null
    }
  }
}

function setAllWritingScenes(enabled: boolean) {
  if (writingBusy.value) return
  writingScenes.value = writingScenes.value.map((s) => ({ ...s, enabled }))
  if (!writingConflict.value) writingError.value = ''
}

function onScheduleTimeInput(item: WritingSettingsSchedule, event: Event) {
  const raw = (event.target as HTMLInputElement).value
  item.time = normalizeHhMm(raw)
  if (!writingConflict.value) writingError.value = ''
}

function onScheduleTimeBlur(item: WritingSettingsSchedule) {
  item.time = normalizeHhMm(item.time)
}

async function saveWriting() {
  if (!store.isManager.value || !writingSaved.value || writingBusy.value || writingConflict.value) return
  const invalid = writingSchedules.value.find((s) => !isValidHhMm(s.time))
  if (invalid) {
    writingError.value = `「${invalid.label}」时间格式无效，请填写有效的 24 小时制时间（HH:MM）。`
    return
  }
  const seq = ++writingReqSeq
  writingBusy.value = 'save'
  writingError.value = ''
  try {
    const updated = await api.saveWritingSettings({
      version: writingSaved.value.version,
      enabled_scenes: writingScenes.value.filter((s) => s.enabled).map((s) => s.key),
      schedules: writingSchedules.value.map((s) => ({
        key: s.key,
        enabled: Boolean(s.enabled),
        time: normalizeHhMm(s.time)
      }))
    })
    if (signal.aborted || seq !== writingReqSeq) return
    applyWritingSettings(updated)
    store.toast('写作与定时草稿设置已保存', 'success')
  } catch (reason) {
    if (signal.aborted || seq !== writingReqSeq) return
    if (reason instanceof ApiError) {
      if (reason.status === 409) {
        writingConflict.value = true
        writingConflictMsg.value =
          reason.message ||
          '写作设置已有更新，当前修改已保留。请重新加载后核对并保存。'
        return
      }
      if (reason.status === 401 || reason.status === 403) {
        handleAccessDenied(reason.status)
        return
      }
      writingError.value = reason.message
    } else {
      writingError.value = '保存写作设置未完成，请确认网络连接后重试。'
    }
  } finally {
    if (seq === writingReqSeq) {
      writingBusy.value = null
    }
  }
}

function handleAccessDenied(status: 401 | 403) {
  rulesPanelRef.value?.resetSession()
  clearWritingState()
  accessError.value = status === 403
    ? '当前账号没有助手设置权限，请刷新页面确认权限。'
    : '登录会话已失效，请重新登录。'
}

function handleSessionUnauthorized() {
  handleAccessDenied(401)
}

// 父页按账号与角色重建面板；先使旧请求失效，防止迟到响应写回。
watch(
  [store.isManager, () => store.state.user?.id, () => store.state.user?.role],
  () => {
    rulesPanelRef.value?.resetSession()
    clearWritingState()
    activeSubTab.value = 'connections'
  },
  { flush: 'sync' }
)

onMounted(() => {
  if (!store.isManager.value) return
  window.addEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  void loadWritingSettings()
})
onBeforeUnmount(() => {
  window.removeEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  lifetime.abort()
  clearWritingState()
})
</script>

<template>
  <div v-if="store.isManager.value" class="assistant-settings-stack">
    <div class="ai-subtabs" role="tablist" aria-label="AI 与模型管理分区">
      <button
        type="button"
        role="tab"
        class="ai-subtab"
        :class="{ active: activeSubTab === 'connections' }"
        :aria-selected="activeSubTab === 'connections'"
        @click="switchSubTab('connections')"
      >
        模型接入
      </button>
      <button
        type="button"
        role="tab"
        class="ai-subtab"
        :class="{ active: activeSubTab === 'writing' }"
        :aria-selected="activeSubTab === 'writing'"
        @click="switchSubTab('writing')"
      >
        写作策略与自动草稿
      </button>
      <button
        type="button"
        role="tab"
        class="ai-subtab"
        :class="{ active: activeSubTab === 'rules' }"
        :aria-selected="activeSubTab === 'rules'"
        @click="switchSubTab('rules')"
      >
        助手规则与调试
      </button>
    </div>

    <ModelConnections v-if="activeSubTab === 'connections'" />

    <p v-else-if="accessError" class="panel t-error" role="alert">{{ accessError }}</p>

    <AssistantRulesPanel
      v-else-if="activeSubTab === 'rules'"
      ref="rulesPanelRef"
      @access-denied="handleAccessDenied"
    />

    <section v-else class="panel writing-panel" aria-label="AI 写作场景与定时任务设置">
      <header class="model-head writing-head">
        <div>
          <h2>AI 写作场景与定时任务设置</h2>
        </div>
        <div class="writing-head-meta">
          <span v-if="writingDirty && !writingConflict" class="tag tag-warning">未保存修改</span>
          <span v-if="writingSaved" class="t-xs t-3 t-num">版本 v{{ writingSaved.version }}</span>
        </div>
      </header>

      <div class="writing-body">
        <div class="writing-rules-box">
          <ul class="writing-rules-list t-xs t-2">
            <li>自动草稿需单独开启。无可用模型时按站内记录整理。</li>
            <li>草稿可在「工作总结」查看和复制，不会自动发送或定稿。</li>
          </ul>
        </div>

        <div v-if="!writingSaved" class="writing-loading-row" role="status">
          <template v-if="writingBusy === 'load'">正在读取写作场景与定时草稿配置…</template>
          <template v-else>
            <span class="t-error">{{ writingError || '未能读取写作设置' }}</span>
            <button type="button" class="btn btn-sm" @click="loadWritingSettings">重试</button>
          </template>
        </div>

        <template v-else>
          <!-- 409 冲突告警条：保留当前未保存表单项，提供重载最新服务端配置按钮 -->
          <div v-if="writingConflict" class="writing-conflict-banner" role="alert">
            <div class="writing-conflict-text">
              <strong>保存遇到版本冲突（409）：</strong>
              <span>{{ writingConflictMsg }}</span>
            </div>
            <button
              type="button"
              class="btn btn-sm"
              :disabled="!!writingBusy"
              @click="loadWritingSettings"
            >
              {{ writingBusy === 'load' ? '加载中…' : '重新加载最新配置' }}
            </button>
          </div>

          <!-- 1. 分场景启用开关 -->
          <div class="writing-section">
            <div class="writing-sec-hd">
              <div class="writing-sec-title">
                <h3>写作场景</h3>
                <span class="tag tag-processing t-num">
                  已启用 {{ enabledSceneCount }} / {{ writingScenes.length }} 个场景
                </span>
              </div>
              <div class="writing-sec-actions">
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="!!writingBusy || enabledSceneCount === writingScenes.length"
                  @click="setAllWritingScenes(true)"
                >
                  全选
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="!!writingBusy || enabledSceneCount === 0"
                  @click="setAllWritingScenes(false)"
                >
                  全部关闭
                </button>
              </div>
            </div>

            <div class="writing-scenes-grid" role="group" aria-label="写作场景开关列表">
              <label
                v-for="scene in writingScenes"
                :key="scene.key"
                class="writing-scene-item"
                :class="{ 'is-enabled': scene.enabled }"
              >
                <input
                  v-model="scene.enabled"
                  type="checkbox"
                  :disabled="!!writingBusy"
                  @change="!writingConflict && (writingError = '')"
                />
                <span class="writing-scene-text">
                  <span class="writing-scene-label">{{ scene.label }}</span>
                  <code class="writing-key-code">{{ scene.key }}</code>
                </span>
              </label>
            </div>
          </div>

          <!-- 2. 定时与事件触发草稿配置 -->
          <div class="writing-section">
            <div class="writing-sec-hd">
              <div class="writing-sec-title">
                <h3>自动草稿</h3>
                <span class="tag tag-default t-num">
                  已启用 {{ enabledScheduleCount }} / {{ writingSchedules.length }} 项
                </span>
              </div>
              <span class="t-xs t-3">24 小时制（HH:MM）· 北京时间</span>
            </div>

            <div class="table-wrap writing-schedule-table-wrap">
              <ResponsiveTable :stack-below="580" class="writing-schedule-table">
                <thead>
                  <tr>
                    <th class="col-ws-enable">启用</th>
                    <th>草稿计划</th>
                    <th>触发时机</th>
                    <th class="col-ws-time">执行 / 基准时间</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="sched in writingSchedules"
                    :key="sched.key"
                    :class="{ 'is-row-enabled': sched.enabled }"
                  >
                    <td class="col-ws-enable">
                      <input
                        v-model="sched.enabled"
                        type="checkbox"
                        :disabled="!!writingBusy"
                        :aria-label="`启用${sched.label}`"
                        @change="!writingConflict && (writingError = '')"
                      />
                    </td>
                    <td>
                      <div class="writing-sched-name">
                        <strong>{{ sched.label }}</strong>
                        <code class="writing-key-code">{{ sched.key }}</code>
                      </div>
                    </td>
                    <td>
                      <span class="tag" :class="scheduleTimingMeta(sched.key).cls">
                        {{ scheduleTimingMeta(sched.key).text }}
                      </span>
                    </td>
                    <td class="col-ws-time">
                      <input
                        type="time"
                        class="input input-sm writing-time-input t-num"
                        :class="{ 'input-error': !isValidHhMm(sched.time) }"
                        step="60"
                        required
                        :disabled="!!writingBusy"
                        :value="sched.time"
                        :aria-label="`${sched.label}时间（HH:MM）`"
                        @input="onScheduleTimeInput(sched, $event)"
                        @blur="onScheduleTimeBlur(sched)"
                      />
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>
          </div>

          <div v-if="writingError" class="model-feedback is-error writing-error-box" role="alert">
            <span>{{ writingError }}</span>
            <button
              type="button"
              class="btn btn-sm"
              :disabled="!!writingBusy"
              @click="loadWritingSettings"
            >
              重试读取
            </button>
          </div>

          <div class="writing-actions">
            <span class="t-xs t-3">
              保存后仅对新生成的内容生效。
            </span>
            <button
              type="button"
              class="btn"
              :disabled="!!writingBusy"
              @click="loadWritingSettings"
            >
              {{ writingBusy === 'load' ? '读取中…' : '重新读取' }}
            </button>
            <button
              type="button"
              class="btn btn-primary"
              :disabled="!!writingBusy || writingConflict || hasInvalidScheduleTime"
              @click="saveWriting"
            >
              {{ writingBusy === 'save' ? '保存中…' : '保存写作设置' }}
            </button>
          </div>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.model-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
  justify-content: space-between;
  border-bottom: 1px solid var(--border-2);
}
.model-head h2 { margin: 0; font-weight: 600; color: var(--text-1); font-size: var(--fs-h3); }
.model-feedback { border-radius: var(--radius); padding: var(--sp-3); margin-bottom: var(--sp-4);
  font-size: var(--fs-sm); background: var(--success-bg); color: var(--success-strong); }
.model-feedback.is-error { background: var(--error-bg); color: var(--error-text); }

.assistant-settings-stack {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-4);
}
.ai-subtabs {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: 6px;
  border-radius: var(--radius);
  background: var(--bg-card);
  border: 1px solid var(--border);
}
.ai-subtab {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  padding: 6px 14px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.ai-subtab:hover {
  color: var(--text-1);
  background: var(--bg-hover);
}
.ai-subtab.active {
  color: var(--primary-active);
  background: var(--primary-bg);
  border-color: var(--primary-border);
  font-weight: 600;
}

.writing-panel {
  container-type: inline-size;
  padding: 0;
  min-width: 0;
  overflow-wrap: anywhere;
}

.writing-head {
  flex-wrap: wrap;
}

.writing-head-meta {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.writing-head-meta .tag {
  margin-left: 0;
}

.writing-body {
  padding: var(--sp-4) var(--sp-5);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-4);
}

.writing-rules-box {
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
}

.writing-rules-list {
  margin: 0;
  padding-left: 18px;
  display: grid;
  gap: 4px;
  line-height: 1.6;
}

.writing-key-code {
  padding: 1px 5px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border);
  font-family: var(--font-mono, monospace);
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.writing-loading-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
  padding: var(--sp-2) 0;
  font-size: var(--fs-sm);
}

.writing-conflict-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  line-height: 1.55;
}

.writing-conflict-text {
  flex: 1 1 320px;
  min-width: 0;
}

.writing-section {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-3);
}

.writing-sec-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.writing-sec-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.writing-sec-title h3 {
  margin: 0;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
}

.writing-sec-actions {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}

.writing-scenes-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 210px), 1fr));
  gap: var(--sp-2);
}

.writing-scene-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-page);
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}

.writing-scene-item:hover {
  border-color: var(--primary-border);
}

.writing-scene-item.is-enabled {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.writing-scene-text {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.writing-scene-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.writing-schedule-table-wrap {
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.writing-schedule-table th,
.writing-schedule-table td {
  vertical-align: middle;
}

.writing-schedule-table .col-ws-enable {
  width: 56px;
  text-align: center;
}

.writing-schedule-table .col-ws-time {
  width: 160px;
}

.writing-schedule-table tr.is-row-enabled {
  background: color-mix(in srgb, var(--primary-bg) 45%, var(--bg-card));
}

.writing-sched-name {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.writing-time-input {
  width: 128px;
  min-width: 0;
  max-width: 100%;
}

.writing-error-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: 0;
}

.writing-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--border-2);
}

.writing-actions > span {
  margin-right: auto;
}

@container (max-width: 360px) {
  .writing-head, .writing-body, .writing-rules-box { padding: var(--sp-3); }
  .writing-head-meta, .writing-sec-actions, .writing-scene-text { flex-wrap: wrap; }
  .writing-scene-label, .writing-panel .tag { max-width: 100%; white-space: normal; }
  .writing-sched-name, .writing-key-code { min-width: 0; max-width: 100%; }
  .writing-time-input { padding-inline: var(--sp-1); }
}

</style>
