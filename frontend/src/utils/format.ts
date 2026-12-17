import type {
  MeetingKind,
  MeetingStatus,
  ProjectStatus,
  SystemRole,
  Todo,
  TodoPriority
} from '@/api/types'

export function todayStr(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function toIsoWithLocalOffset(datetimeLocal: string | null | undefined): string | null {
  if (!datetimeLocal || !datetimeLocal.trim()) return null
  const raw = datetimeLocal.trim()
  if (/Z$|[+-]\d{2}:\d{2}$/.test(raw)) return raw
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return null
  const off = -d.getTimezoneOffset()
  const sign = off >= 0 ? '+' : '-'
  const abs = Math.abs(off)
  const hh = String(Math.floor(abs / 60)).padStart(2, '0')
  const mm = String(abs % 60).padStart(2, '0')
  const normalized = raw.length === 16 ? `${raw}:00` : raw
  return `${normalized}${sign}${hh}:${mm}`
}

export function toDatetimeLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${y}-${m}-${day}T${hh}:${mm}`
}

export function shortMd(dateStr: string | null | undefined): string {
  if (!dateStr) return '—'
  const s = dateStr.slice(0, 10)
  return s.length >= 10 ? s.slice(5).replace('-', '.') : s
}

export function shortDate(dateStr: string | null | undefined): string {
  if (!dateStr) return '—'
  return dateStr.slice(0, 10)
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.replace('T', ' ').slice(0, 19)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const ss = String(d.getSeconds()).padStart(2, '0')
  return `${y}-${m}-${day} ${hh}:${mm}:${ss}`
}

export function calcRate(done: number, total: number): number | null {
  if (!total || total <= 0) return null
  return Math.round((done / total) * 100)
}

export const DOMAIN_ACCOUNT_RE = /^[A-Za-z0-9][A-Za-z0-9_. -]{0,127}$/

export function isValidDomainAccount(raw: string | null | undefined): boolean {
  const value = (raw || '').trim()
  return Boolean(value && value.length <= 128 && DOMAIN_ACCOUNT_RE.test(value))
}

export function isReservedAdminAccount(username: string | null | undefined): boolean {
  return (username || '').trim().toLowerCase() === 'admin'
}

export function roleLabel(role: SystemRole | string | undefined): string {
  switch (role) {
    case 'admin':
      return '系统管理员'
    case 'sre':
      return '系统 SRE'
    case 'pending':
      return '待开通'
    default:
      return '普通成员'
  }
}

export function priorityLabel(p: TodoPriority | string | undefined): string {
  switch (p) {
    case 'urgent':
      return '紧急'
    case 'high':
      return '高'
    case 'medium':
      return '中'
    case 'low':
      return '低'
    default:
      return p || '中'
  }
}

export function priorityWeight(p: TodoPriority | string | undefined): number {
  switch (p) {
    case 'urgent':
      return 0
    case 'high':
      return 1
    case 'medium':
      return 2
    case 'low':
      return 3
    default:
      return 2
  }
}

export function priorityTagClass(p: TodoPriority | string | undefined): string {
  if (p === 'urgent') return 'tag-error'
  if (p === 'high') return 'tag-warning'
  return 'tag-default'
}

export function todoStatusMeta(todo: Pick<Todo, 'status' | 'overdue' | 'block_reason'>): {
  cls: string
  label: string
} {
  if (todo.status === 'done') return { cls: 'tag-success', label: '已完成' }
  if (todo.overdue) return { cls: 'tag-error', label: '逾期' }
  if (todo.block_reason) return { cls: 'tag-warning', label: '阻塞' }
  if (todo.status === 'doing') return { cls: 'tag-processing', label: '进行中' }
  return { cls: 'tag-default', label: '未开始' }
}

export function projectStatusLabel(s: ProjectStatus | string | undefined): string {
  switch (s) {
    case 'not_started':
      return '未开始'
    case 'active':
      return '进行中'
    case 'completed':
      return '已完成'
    case 'paused':
      return '暂缓'
    default:
      return s || '进行中'
  }
}

export function projectStatusTagClass(s: ProjectStatus | string | undefined): string {
  switch (s) {
    case 'not_started':
      return 'tag-default'
    case 'active':
      return 'tag-processing'
    case 'completed':
      return 'tag-success'
    case 'paused':
      return 'tag-warning'
    default:
      return 'tag-default'
  }
}

export function meetingKindLabel(kind: MeetingKind | string | undefined): string {
  return kind === 'month' ? '月度会议' : '周例会'
}

export function meetingStatusLabel(s: MeetingStatus | string | undefined): string {
  switch (s) {
    case 'draft':
      return '筹备中'
    case 'locked':
      return '议程已锁定'
    case 'live':
      return '进行中'
    case 'ended':
      return '已结束'
    default:
      return s || '筹备中'
  }
}

export function meetingStatusTagClass(s: MeetingStatus | string | undefined): string {
  switch (s) {
    case 'draft':
      return 'tag-default'
    case 'locked':
      return 'tag-warning'
    case 'live':
      return 'tag-processing'
    case 'ended':
      return 'tag-success'
    default:
      return 'tag-default'
  }
}

export type JiraFields = Pick<Todo,
  'jira_key' | 'jira_status' | 'jira_gateway' | 'jira_assignee_name' | 'jira_assignee_account' |
  'sync_state' | 'sync_error'
>

// 旧会议快照可能没有 Jira 字段。只取这些字段，不覆盖本地任务进度和操作权限。
export function jiraFields(item: { id: number } & Partial<JiraFields>): JiraFields {
  return {
    jira_key: item.jira_key ?? null,
    jira_status: item.jira_status ?? '',
    jira_gateway: item.jira_gateway,
    jira_assignee_name: item.jira_assignee_name,
    jira_assignee_account: item.jira_assignee_account,
    sync_state: item.sync_state || 'unlinked',
    sync_error: item.sync_error ?? ''
  }
}

// 日期查询命中的同类任务可能有较新的 Jira 回写。保留详情的本地字段和未命中行。
export function mergeJiraFields<T extends { id: number } & JiraFields>(tasks: T[], hits: ({ id: number } & JiraFields)[]): T[] {
  const byId = new Map(hits.map(hit => [hit.id, hit]))
  return tasks.map(task => {
    const hit = byId.get(task.id)
    return hit ? { ...task, ...jiraFields(hit) } : task
  })
}

export function jiraReadFailed(item: JiraFields): boolean {
  return Boolean(item.jira_key && item.sync_state === 'synced' && item.sync_error?.trim())
}

export function jiraStatusText(item: JiraFields): string {
  if (item.jira_status?.trim()) return item.jira_status
  return item.jira_key ? '待回查' : '—'
}

// Match whole workflow labels only. Custom states keep their original text.
export function jiraStatusClass(status?: string | null): string {
  const label = status?.trim().toLowerCase() || ''
  if (['待办', '待处理', '待开始', '待确认', '待验收', '待审核', '待验证', '待复核', '待测试', '待分配', '未开始', '新建', 'open', 'to do', 'todo', 'pending'].includes(label)) return 'tag-warning'
  if (['进行中', '处理中', '实施中', '开发中', '测试中', '已重开', '重新打开', 'in progress', 'reopened'].includes(label)) return 'tag-processing'
  if (['完成', '已完成', '已解决', '已关闭', '已办结', '已验收', 'done', 'resolved', 'closed'].includes(label)) return 'tag-success'
  if (['阻塞', '已阻塞', '失败', '异常', '已驳回', '已拒绝', 'blocked', 'failed', 'rejected'].includes(label)) return 'tag-error'
  return 'tag-default'
}

export function jiraAssigneeText(item: JiraFields): string {
  const name = item.jira_assignee_name?.trim()
  const account = item.jira_assignee_account?.trim()
  if (name && account && name !== account) return `${name}（${account}）`
  return name || account || ''
}

// 同步结果独立于 Jira 工作流状态，不能用“已关联”推断远端已完成。
export function syncStateMeta(todo: JiraFields) {
  const st = todo.sync_state
  if (jiraReadFailed(todo)) {
    return { cls: 'tag-warning', label: '查单失败', tip: todo.sync_error }
  }
  if (st === 'failed') {
    return {
      cls: 'tag-error',
      label: todo.jira_key ? '同步失败' : '建单失败',
      tip: todo.sync_error || 'Jira 同步失败'
    }
  }
  if (st === 'queued' || st === 'running' || st === 'pending') {
    return { cls: 'tag-processing', label: '同步中…', tip: '正在与 Jira 同步' }
  }
  if (st === 'uncertain') {
    return {
      cls: 'tag-warning',
      label: '同步待确认',
      tip: todo.sync_error || (todo.jira_gateway
        ? 'Jira 同步结果待确认，请勿重复提交，先按请求编号核对日志'
        : 'Jira 请求超时或状态不确定，可重试核对')
    }
  }
  return { cls: 'tag-default', label: todo.jira_key ? '' : '未转', tip: '' }
}
