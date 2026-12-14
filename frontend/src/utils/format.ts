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

export function syncStateMeta(todo: Pick<Todo, 'jira_key' | 'sync_state' | 'sync_error' | 'jira_gateway' | 'jira_status' | 'jira_assignee_name' | 'jira_assignee_account'>): {
  cls: string
  label: string
  tip: string
} {
  const st = todo.sync_state || 'unlinked'
  if (st === 'failed') {
    return {
      cls: 'tag-error',
      label: todo.jira_key ? `${todo.jira_key} · 同步失败` : '转Jira失败',
      tip: todo.sync_error || 'Jira 同步失败'
    }
  }
  if (st === 'queued' || st === 'running' || st === 'pending') {
    return {
      cls: 'tag-processing',
      label: todo.jira_key ? `${todo.jira_key} · 同步中` : '同步中…',
      tip: '正在与 Jira 同步'
    }
  }
  if (st === 'uncertain') {
    return {
      cls: 'tag-warning',
      label: '状态待确认',
      tip:
        todo.sync_error ||
        (todo.jira_gateway
          ? 'Jira 同步结果待确认，请勿重复提交，先按请求编号核对日志'
          : 'Jira 请求超时或状态不确定，可重试核对')
    }
  }
  if (todo.jira_key) {
    return {
      cls: 'tag-success',
      label: todo.jira_gateway && todo.jira_status ? `${todo.jira_key} · ${todo.jira_status}` : todo.jira_key,
      tip: todo.jira_gateway
        ? (todo.jira_status
          ? `Jira 经办人：${todo.jira_assignee_name || '未分配'}${todo.jira_assignee_account ? '（' + todo.jira_assignee_account + '）' : ''}`
          : '已建单，等待读取 Jira 状态')
        : '已关联 Jira'
    }
  }
  return {
    cls: 'tag-default',
    label: '未转',
    tip: ''
  }
}
