import { apiRequest } from './client'

export type PushRuleKind = 'summary' | 'overdue_todo' | 'due_soon_todo'

export interface PushOverdueItem {
  id: number
  task_type: 'todo' | 'remediation'
  kind?: 'todo' | 'short' | 'long' | string
  title: string
  project_id: number
  project_name: string
  assignee: string
  assignee_name: string
  due_date: string | null
  overdue_days: number
  days_left?: number
}

export interface PushDraft {
  name: string
  kind: PushRuleKind
  group_id: string
  lookback_days: number
  include_remediation: boolean
  project_group_ids: number[]
  message: string
  enabled: boolean
  weekdays: number[]
  time: string
}

export interface PushRule extends PushDraft {
  id: number
  version: number
  next_run_at: string | null
  warnings?: string[]
}

export interface PushPreview {
  preview_key: string
  kind?: PushRuleKind
  start_date: string
  end_date: string
  group_id: string
  gateway_configured: boolean
  content: string
  warnings?: string[]
  projects: {
    id: number
    name: string
    submitted: boolean
    sres: string[]
    due_soon_count?: number
    overdue_count?: number
    task_count?: number
  }[]
  recipients: {
    username: string
    name: string
    has_mobile: boolean
    due_soon_count?: number
    overdue_count?: number
    task_count?: number
  }[]
  task_items?: PushOverdueItem[]
  due_soon_items?: PushOverdueItem[]
  overdue_items?: PushOverdueItem[]
  missing_mobile_names?: string[]
}

export interface PushRun {
  id: number
  rule_name: string
  source: 'manual' | 'scheduled'
  status: 'sending' | 'sent' | 'failed' | 'unknown' | 'skipped'
  detail: string
  project_count: number
  recipient_count: number
  created_at: string
}

export interface PushContact {
  username: string
  name: string
  mobile: string
  role?: string
}

interface Page<T> {
  items: T[]
  total: number
}

export const push = {
  rules: (page: number) => apiRequest<Page<PushRule> & { gateway_configured: boolean }>('/api/push/rules', { query: { page, page_size: 10 } }),
  save: (rule: PushRule | null, data: PushDraft) => rule
    ? apiRequest<PushRule>(`/api/push/rules/${rule.id}`, { method: 'PATCH', body: { ...data, version: rule.version } })
    : apiRequest<PushRule>('/api/push/rules', { method: 'POST', body: { ...data } }),
  remove: (rule: PushRule) => apiRequest<void>(`/api/push/rules/${rule.id}`, { method: 'DELETE', body: { version: rule.version } }),
  preview: (id: number) => apiRequest<PushPreview>(`/api/push/rules/${id}/preview`),
  send: (rule: PushRule, requestId: string, previewKey: string) => apiRequest<PushRun>(`/api/push/rules/${rule.id}/send`, {
    method: 'POST', body: { version: rule.version, request_id: requestId, preview_key: previewKey }
  }),
  runs: (page: number) => apiRequest<Page<PushRun>>('/api/push/runs', { query: { page, page_size: 10 } }),
  contacts: (page: number, search: string, scope?: 'all' | 'sre', missing?: boolean) =>
    apiRequest<Page<PushContact>>('/api/push/contacts', {
      query: {
        page,
        page_size: 10,
        search,
        ...(scope ? { scope } : {}),
        ...(missing ? { missing: 1 } : {})
      }
    }),
  saveContact: (person: PushContact, mobile: string) => apiRequest<PushContact>(`/api/push/contacts/${encodeURIComponent(person.username)}`, {
    method: 'PUT', body: { mobile, previous_mobile: person.mobile }
  })
}

export const weekLabels = ['一', '二', '三', '四', '五', '六', '日']

export function scheduleText(days: number[], time: string) {
  const selected = [...days].sort()
  const prefix = selected.length === 7 ? '每天' : selected.join() === '1,2,3,4,5' ? '工作日' : '周' + selected.map(day => weekLabels[day - 1]).join('、')
  return prefix + ' ' + time.slice(0, 5)
}
