import { computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { api } from '@/api/client'
import type { JiraStatusRecord } from '@/api/types'

const intervalMs = 60_000
const requestTimeoutMs = 15_000
const batchSize = 100
type LocalRow = JiraStatusRecord & { version: number }
type VisibleRows = { todos?: LocalRow[]; tasks?: LocalRow[] }

// 只重读站内状态。页码、筛选或行内容变更时，丢弃旧批次，避免覆盖本地操作。
export function useJiraStatusRefresh(visibleRows: () => VisibleRows, revision: () => number) {
  const targets = computed(() => {
    const rows = visibleRows()
    return (['todos', 'tasks'] as const).flatMap(kind =>
      (rows[kind] ?? []).filter(row => row.jira_key).map(row => ({ kind, row, id: row.id, key: row.jira_key }))
    )
  })

  let mounted = false
  let due = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let requestTimer: ReturnType<typeof setTimeout> | undefined
  let current: AbortController | undefined

  function schedule() {
    if (!mounted || document.hidden || current || timer !== undefined || !targets.value.length) return
    timer = setTimeout(refresh, Math.max(0, due - Date.now()))
  }

  function invalidate() {
    clearTimeout(timer)
    timer = undefined
    clearTimeout(requestTimer)
    current?.abort()
    schedule()
  }

  async function refresh() {
    timer = undefined
    if (!mounted || document.hidden || current || !targets.value.length) return
    const visible = targets.value
    const batch = visible.map(target => ({
      ...target, version: target.row.version, status: target.row.jira_status,
      state: target.row.sync_state, error: target.row.sync_error
    }))
    const seq = revision()
    const controller = new AbortController()
    // 即使底层读取未响应 abort，也能释放本轮并丢弃后续迟到的结果。
    const cancelled = new Promise<null>(resolve => {
      controller.signal.addEventListener('abort', () => resolve(null), { once: true })
    })
    current = controller
    due = Date.now() + intervalMs
    const stale = () => controller.signal.aborted || document.hidden || revision() !== seq || targets.value !== visible
    const updates: [typeof batch[number], JiraStatusRecord][] = []
    try {
      for (let i = 0; i < batch.length; i += batchSize) {
        const part = batch.slice(i, i + batchSize)
        requestTimer = setTimeout(() => controller.abort(), requestTimeoutMs)
        const request = api.jiraStatuses(
          part.filter(t => t.kind === 'todos').map(t => t.id),
          part.filter(t => t.kind === 'tasks').map(t => t.id),
          controller.signal
        )
        const result = await Promise.race([request, cancelled])
        clearTimeout(requestTimer)
        if (!result || stale()) return
        const byId = {
          todos: new Map(result.todos.map(item => [item.id, item])),
          tasks: new Map(result.tasks.map(item => [item.id, item]))
        }
        for (const target of part) {
          const hit = byId[target.kind].get(target.id)
          if (hit && hit.jira_key === target.key) updates.push([target, hit])
        }
      }
      // 整批读完再写入，避免首批状态变化影响“Jira 异常”筛选下后续批次的目标行。
      for (const [before, hit] of updates) {
        const row = before.row
        if (row.version !== before.version || row.jira_status !== before.status ||
            row.sync_state !== before.state || row.sync_error !== before.error) continue
        row.jira_status = hit.jira_status
        row.sync_state = hit.sync_state
        row.sync_error = hit.sync_error
      }
    } catch {
      // 网络中断或主动取消时保留上次读数，不触发建单重试。
    } finally {
      clearTimeout(requestTimer)
      requestTimer = undefined
      current = undefined
      // 一轮串行查询已超过周期时，从结束时重新计时，不立即补发。
      if (!document.hidden && Date.now() >= due) due = Date.now() + intervalMs
      schedule()
    }
  }

  watch(targets, invalidate)
  onMounted(() => {
    mounted = true
    due = Date.now() + intervalMs
    document.addEventListener('visibilitychange', invalidate)
    schedule()
  })
  onBeforeUnmount(() => {
    mounted = false
    document.removeEventListener('visibilitychange', invalidate)
    invalidate()
  })
}
