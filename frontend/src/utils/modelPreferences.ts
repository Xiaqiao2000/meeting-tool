import { computed, ref, watch } from 'vue'
import { ApiError, apiRequest, sessionUnauthorizedEvent } from '@/api/client'
import { useAppStore } from '@/stores/app'
import { appBasePath } from '@/utils/basePath'

export interface AvailableModel {
  id: string
  label: string
  description: string
  reasoning?: boolean
}

export interface ModelConfig {
  llm_enabled: boolean
  model_id: string
  model_label: string
  models: AvailableModel[]
  default_id: string
  personal_id: string
  preference_unavailable: boolean
  fallback_from_unavailable?: boolean
  can_manage: boolean
}

// Share only the member-facing list. Never put provider addresses or secrets in this cache.
const store = useAppStore()
const endpoint = '/api/assistant/config'
const changedKey = 'omt:model-change:' + appBasePath()
const config = ref<ModelConfig | null>(null)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const account = computed(() => {
  const u = store.state.user
  return u?.active && !store.isPending.value ? JSON.stringify([u.id, u.role]) : ''
})
let pending: Promise<ModelConfig | null> | null = null
let controller: AbortController | null = null

function clear() {
  controller?.abort()
  controller = null
  pending = null
  config.value = null
  error.value = ''
  saving.value = loading.value = false
}

watch(account, clear, { flush: 'sync' })
window.addEventListener(sessionUnauthorizedEvent, clear)
window.addEventListener('storage', event => {
  if (event.key === changedKey && config.value) void load(true)
})

function announceChange() {
  // Other windows fetch their own authorized state. Only invalidate, never share data.
  try { localStorage.setItem(changedKey, String(Date.now())) } catch { /* storage disabled */ }
}

function request(modelId?: string): Promise<ModelConfig | null> {
  controller?.abort()
  const ctrl = new AbortController()
  controller = ctrl
  saving.value = modelId !== undefined
  loading.value = true
  error.value = ''
  pending = apiRequest<ModelConfig>(endpoint, {
    signal: ctrl.signal,
    ...(modelId === undefined ? {} : { method: 'POST', body: { model_id: modelId } })
  }).then(data => {
    if (ctrl.signal.aborted) return null
    config.value = data
    return data
  }).catch(reason => {
    if (ctrl.signal.aborted) return null
    if (reason instanceof ApiError && [401, 403].includes(reason.status)) config.value = null
    error.value = reason instanceof ApiError ? reason.message : '网络连接异常，请稍后重试。'
    return null
  }).finally(() => {
    if (ctrl !== controller) return
    controller = null
    pending = null
    saving.value = loading.value = false
  })
  return pending
}

function load(force = false): Promise<ModelConfig | null> {
  if (!account.value) return Promise.resolve(null)
  if (pending && (!force || saving.value)) return pending
  if (!force && config.value) return Promise.resolve(config.value)
  return request()
}

async function setPreferred(id: string) {
  if (!account.value || saving.value) return false
  const result = await request(id)
  if (!result) {
    if (error.value) store.toast(error.value, 'error')
    return false
  }
  announceChange()
  store.toast(id ? '已设为我的默认' : '已跟随全站默认', 'success')
  return true
}

async function refreshAfterManagement() {
  announceChange()
  await load(true)
}

function effectiveModelId(id = ''): string {
  if (id) return id
  const data = config.value
  if (data?.fallback_from_unavailable && data.model_id) return data.model_id
  if (data?.preference_unavailable && !data.model_id) return 'local'
  return data?.model_id || 'local'
}

function isUnavailable(id = '') {
  const data = config.value
  if (!data) return false
  // Smooth auto-fallback: stale personal preference never blocks work when a site default or local mode is available.
  if (!id) return Boolean(data.preference_unavailable && !data.fallback_from_unavailable && data.models.length > 0 && !data.model_id)
  return Boolean(id && id !== 'local' && !data.models.some(item => item.id === id))
}

function isFallbackFromUnavailable(id = '') {
  const data = config.value
  return Boolean(!id && data?.fallback_from_unavailable)
}

function modelLabel(id = '') {
  const key = effectiveModelId(id)
  if (isUnavailable(id)) return '模型已停用'
  if (key === 'local') return '按记录整理'
  return config.value?.models.find(item => item.id === key)?.label || config.value?.model_label || ''
}

export function useModelPreferences() {
  return {
    config, loading, saving, error, load, setPreferred, refreshAfterManagement,
    effectiveModelId, isUnavailable, isFallbackFromUnavailable, modelLabel
  }
}
