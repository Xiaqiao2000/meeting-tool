import { onBeforeUnmount, onMounted, ref, toRaw, watch } from 'vue'
import { api, ApiError } from '@/api/client'
import type { Meeting } from '@/api/types'

const intervalMs = 10_000
const requestTimeoutMs = 15_000

// 跨浏览器补齐站内变更。待办、上期遗留和结论执行情况可独立于会议版本变化。
export function useLiveMeetingRefresh(
  current: () => Meeting | null,
  apply: (meeting: Meeting) => void,
  unavailable: (error: ApiError) => void
) {
  const visible = ref(!document.hidden)
  const onVisibility = () => { visible.value = !document.hidden }
  onMounted(() => document.addEventListener('visibilitychange', onVisibility))
  onBeforeUnmount(() => document.removeEventListener('visibilitychange', onVisibility))

  watch([current, visible], ([base, shown], [, wasShown], onCleanup) => {
    if (!shown || !base || (base.status !== 'locked' && base.status !== 'live') || base.voided_at) return
    let timer: ReturnType<typeof setTimeout>
    let request: AbortController | undefined
    let stopped = false
    let snapshot = toRaw(base)
    const refresh = async () => {
      const controller = new AbortController()
      request = controller
      timer = setTimeout(() => controller.abort(), requestTimeoutMs)
      const stale = () => controller.signal.aborted || document.hidden || current() !== base
      try {
        const cancelled = new Promise<null>(resolve => {
          controller.signal.addEventListener('abort', () => resolve(null), { once: true })
        })
        const next = await Promise.race([api.getMeeting(base.id, controller.signal, snapshot), cancelled])
        if (!next || stale() || next === snapshot || next.id !== base.id || next.version < base.version) return
        // 操作回包、无校验头的代理仍可能返回完整内容，不重复触发表单回填。
        if (JSON.stringify(next) !== JSON.stringify(snapshot)) apply(next)
        snapshot = next
      } catch (error) {
        // 临时断网保留当前页面，权限撤销或会议作废后立即退出可写状态。
        if (!stale() && error instanceof ApiError && [401, 403, 404].includes(error.status)) unavailable(error)
      } finally {
        clearTimeout(timer)
        request = undefined
        if (!stopped) timer = setTimeout(refresh, intervalMs)
      }
    }
    timer = setTimeout(refresh, wasShown === false ? 0 : intervalMs)
    onCleanup(() => {
      stopped = true
      clearTimeout(timer)
      request?.abort()
    })
  }, { immediate: true })
}
