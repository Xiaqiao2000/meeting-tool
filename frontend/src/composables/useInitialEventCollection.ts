import { ref, watch } from 'vue'
import { api } from '@/api/client'

export function useInitialEventCollection(projectId: () => number, refresh: () => Promise<unknown>) {
  const initialMessage = ref('')

  watch(projectId, (id, _, onCleanup) => {
    let active = true
    let timer: number | undefined
    let sawPending = false
    initialMessage.value = ''
    if (!id) return
    onCleanup(() => { active = false; window.clearTimeout(timer) })
    async function check() {
      try {
        const status = await api.initialEventCollection(id)
        if (!active || !status.total) return
        const done = status.total - status.pending
        if (status.pending) {
          sawPending = true
          initialMessage.value = status.configured
            ? `正在按项目周期首次采集，已处理 ${done}/${status.total} 个系统`
            : '首次采集等待配置生产事件接口'
          timer = window.setTimeout(check, status.configured ? 3000 : 30000)
        } else {
          initialMessage.value = `首次采集已结束，${done - status.failed - status.skipped} 个系统成功`
            + (status.failed ? `，${status.failed} 个失败，可手动补采` : '')
            + (status.skipped ? `，${status.skipped} 个已跳过` : '')
          if (sawPending) {
            sawPending = false
            try {
              await refresh()
            } catch {
              // ignore refresh errors after initial collection completes
            }
          }
        }
      } catch {
        if (active) initialMessage.value = '暂时无法读取首次采集状态'
      }
    }
    void check()
  }, { immediate: true })
  return initialMessage
}
