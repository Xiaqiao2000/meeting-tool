/**
 * Four-state Jira workflow status classification (未开始 / 进行中 / 已完成 / 已取消)
 * with distinct color classes and hover details formatting.
 */

export type JiraFourStateKey = 'not_started' | 'in_progress' | 'done' | 'cancelled'

export interface JiraFourStateMeta {
  key: JiraFourStateKey
  label: string
  pillClass: string
  dotClass: string
  rawStatus: string
}

const CANCELLED_EXACT = new Set([
  '已取消',
  '取消',
  '已作废',
  '作废',
  '已拒绝',
  '已驳回',
  '拒绝',
  '驳回',
  '关闭(取消)',
  '已关闭(取消)',
  '无需处理',
  '不需要处理',
  '不予处理',
  'cancelled',
  'canceled',
  'rejected',
  'void',
  'voided',
  'discarded',
  'dropped',
  "won't do",
  'wont do',
  'wontfix',
  "won't fix",
  'duplicate'
])

const DONE_EXACT = new Set([
  '已完成',
  '完成',
  '已解决',
  '已关闭',
  '已办结',
  '已验收',
  '已上线',
  '已结案',
  '结束',
  '已结束',
  'done',
  'resolved',
  'closed',
  'completed',
  'complete',
  'finished'
])

const IN_PROGRESS_EXACT = new Set([
  '进行中',
  '处理中',
  '实施中',
  '开发中',
  '测试中',
  '验证中',
  '评审中',
  '复核中',
  '审批中',
  '待验收',
  '待审核',
  '待验证',
  '待复核',
  '待测试',
  '待确认',
  '已重开',
  '重新打开',
  '阻塞',
  '已阻塞',
  'in progress',
  'in_progress',
  'doing',
  'processing',
  'reopened',
  'testing',
  'in review',
  'reviewing',
  'verifying',
  'blocked'
])

const NOT_STARTED_EXACT = new Set([
  '未开始',
  '待办',
  '待处理',
  '待开始',
  '待分配',
  '新建',
  '开放',
  '已受理',
  '未处理',
  'open',
  'to do',
  'todo',
  'new',
  'pending',
  'backlog',
  'not started',
  'unassigned'
])

export function classifyJiraFourState(
  rawStatus?: string | null,
  opts?: { localDone?: boolean; localStatus?: string | null }
): JiraFourStateMeta {
  const trimmed = (rawStatus || '').trim()
  const lower = trimmed.toLowerCase()

  if (lower) {
    if (
      CANCELLED_EXACT.has(lower) ||
      lower.includes('取消') ||
      lower.includes('作废') ||
      lower.includes('驳回') ||
      lower.includes('拒绝') ||
      lower.includes('cancel') ||
      lower.includes('reject') ||
      lower.includes('wont')
    ) {
      return {
        key: 'cancelled',
        label: '已取消',
        pillClass: 'jira-st-cancelled',
        dotClass: 'jira-dot-cancelled',
        rawStatus: trimmed
      }
    }
    if (
      DONE_EXACT.has(lower) ||
      lower.includes('已完成') ||
      lower.includes('已关闭') ||
      lower.includes('已解决') ||
      lower.includes('已办结') ||
      lower.includes('已验收')
    ) {
      return {
        key: 'done',
        label: '已完成',
        pillClass: 'jira-st-done',
        dotClass: 'jira-dot-done',
        rawStatus: trimmed
      }
    }
    if (
      IN_PROGRESS_EXACT.has(lower) ||
      lower.includes('进行中') ||
      lower.includes('处理中') ||
      lower.includes('开发中') ||
      lower.includes('测试中') ||
      lower.includes('实施中') ||
      lower.includes('验证中') ||
      lower.includes('in progress')
    ) {
      return {
        key: 'in_progress',
        label: '进行中',
        pillClass: 'jira-st-in-progress',
        dotClass: 'jira-dot-in-progress',
        rawStatus: trimmed
      }
    }
    if (NOT_STARTED_EXACT.has(lower)) {
      return {
        key: 'not_started',
        label: '未开始',
        pillClass: 'jira-st-not-started',
        dotClass: 'jira-dot-not-started',
        rawStatus: trimmed
      }
    }
  }

  // Fallback when remote Jira status hasn't synced yet or is blank
  if (opts?.localDone || opts?.localStatus === 'done') {
    return {
      key: 'done',
      label: '已完成',
      pillClass: 'jira-st-done',
      dotClass: 'jira-dot-done',
      rawStatus: trimmed
    }
  }
  if (opts?.localStatus === 'doing') {
    return {
      key: 'in_progress',
      label: '进行中',
      pillClass: 'jira-st-in-progress',
      dotClass: 'jira-dot-in-progress',
      rawStatus: trimmed
    }
  }
  return {
    key: 'not_started',
    label: '未开始',
    pillClass: 'jira-st-not-started',
    dotClass: 'jira-dot-not-started',
    rawStatus: trimmed
  }
}
