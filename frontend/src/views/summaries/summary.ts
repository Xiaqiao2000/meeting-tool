import { onBeforeUnmount, reactive } from 'vue'
import { api, ApiError } from '@/api/client'
import type { QuarterlyHistoryCard, SummaryHistoryItem, WritingPeriod, WritingScope } from '@/api/types'
import { formatServiceError, useAppStore } from '@/stores/app'
import { lastDayOfMonth } from '@/utils/dateRangeFilter'

export const PERIOD_OPTIONS: ReadonlyArray<{ value: WritingPeriod; label: string }> = [
  { value: 'day', label: '日报' },
  { value: 'week', label: '周报' },
  { value: 'month', label: '月报' },
  { value: 'quarter', label: '季报' },
  { value: 'year', label: '年报' },
  { value: 'custom', label: '自定义' }
]

const SCENE_LABELS: Record<string, string> = {
  summary: '工作总结',
  quarterly: '季度总结',
  workbench: '工作台摘要',
  todos: '待办盘点',
  project: '项目概览',
  progress: '项目进展',
  analytics: '健康度分析',
  event: '事件复盘',
  remediation: '事件整改',
  agenda: '会议议程',
  minutes: '会议纪要',
  conclusion: '会议结论',
  knowledge: '经验知识',
  handover: '项目交接',
  jira: 'Jira 同步',
  screen: 'OPS 投屏',
  push: '消息推送'
}

export function sceneLabel(scene: string | undefined): string {
  if (!scene) return '其他场景'
  return SCENE_LABELS[scene] || scene
}

export function scopeLabel(sc: WritingScope | string | undefined): string {
  if (sc === 'project') return '项目'
  if (sc === 'team') return '团队'
  return '个人'
}

export function periodLabel(p: WritingPeriod | string | undefined): string {
  const found = PERIOD_OPTIONS.find((o) => o.value === p)
  return found ? found.label : p || '总结'
}

export function quarterRange(year: number, quarter: number) {
  return {
    start: `${year}-${String(quarter * 3 - 2).padStart(2, '0')}-01`,
    end: lastDayOfMonth(year, quarter * 3)
  }
}

export function quarterLocation(scope: WritingScope, projectId: number | null, year: number, quarter: number) {
  return {
    name: 'quarterly',
    query: {
      scope, year: String(year), quarter: String(quarter),
      ...(scope === 'project' && projectId ? { project_id: String(projectId) } : {})
    }
  }
}

export function quarterKey(item: Pick<QuarterlyHistoryCard, 'project_id' | 'year' | 'quarter'>) {
  return `quarter:${item.project_id ?? 'personal'}:${item.year}:${item.quarter}`
}

export interface SummaryHistory {
  items: SummaryHistoryItem[]
  loading: boolean
  error: string
}

export function useSummaryHistory(onAccessLost: (reason: string) => void) {
  const store = useAppStore()
  const history = reactive<SummaryHistory>({ items: [], loading: false, error: '' })
  let active: AbortController | undefined

  function clearHistory() {
    active?.abort()
    history.items = []
    history.error = ''
    history.loading = false
  }

  async function loadReportsList(silent = false) {
    const viewer = store.state.user
    if (!viewer || store.isPending.value) return null
    active?.abort()
    const ctrl = new AbortController()
    active = ctrl
    if (!silent) history.loading = true
    try {
      const [list] = await Promise.all([
        api.listWritingReports(ctrl.signal),
        api.verifyWritingViewer(viewer, ctrl.signal)
      ])
      if (ctrl.signal.aborted) return null
      history.items = list
      history.error = ''
      return list
    } catch (err) {
      if (ctrl.signal.aborted) return null
      if (err instanceof ApiError && [401, 403, 404].includes(err.status)) {
        clearHistory()
        onAccessLost(err.message || '账号或权限已变化，请刷新后重试。')
      } else if (!silent || !history.items.length) {
        history.error = formatServiceError(err, '加载历史总结失败')
      }
      return null
    } finally {
      if (active === ctrl) history.loading = false
    }
  }

  onBeforeUnmount(clearHistory)
  return { history, loadReportsList, clearHistory }
}
