import type { Todo } from '@/api/types'

/**
 * 判断待办是否处于未关联 Jira 且未进入同步/异常队列的可首次建单状态。
 */
export function isTodoJiraUnlinked(todo: Pick<Todo, 'jira_key' | 'sync_state'>): boolean {
  return !todo.jira_key && (!todo.sync_state || todo.sync_state === 'unlinked')
}

/**
 * 判断待办是否处于 Jira 同步失败或状态待确认、需要展示重试入口的状态。
 */
export function isTodoJiraRetryable(todo: Pick<Todo, 'sync_state' | 'jira_gateway'>): boolean {
  return todo.sync_state === 'failed' || (todo.sync_state === 'uncertain' && !todo.jira_gateway)
}

/**
 * 判断行内是否应展示可直接点击的「转 Jira」按钮（独立 Jira 权限校验 + 只读限制）。
 */
export function canInlineCreateJiraTodo(
  todo: Pick<Todo, 'jira_key' | 'sync_state'>,
  canManageJira: boolean,
  readOnly = false
): boolean {
  return !readOnly && canManageJira && isTodoJiraUnlinked(todo)
}

/**
 * 判断行内是否应展示「重试」按钮。
 */
export function canRetryJiraTodo(
  todo: Pick<Todo, 'sync_state' | 'jira_gateway'>,
  canManageJira: boolean,
  readOnly = false
): boolean {
  return !readOnly && canManageJira && isTodoJiraRetryable(todo)
}

/**
 * 从已勾选待办中筛选出当前可提交建单的集合。
 */
export function filterJiraSubmittableTodos(
  todos: Todo[],
  canManageJiraForTodo: (todo: Todo) => boolean,
  readOnly = false
): Todo[] {
  if (readOnly) return []
  return todos.filter((t) => canInlineCreateJiraTodo(t, canManageJiraForTodo(t), readOnly))
}

/**
 * 按可建单条数返回工具栏/底栏按钮文案：0 条空串（隐藏）、1 条「转 Jira」、2 条及以上「批量转 Jira（N）」。
 */
export function formatJiraActionLabel(count: number): string {
  if (count === 1) return '转 Jira'
  if (count >= 2) return `批量转 Jira（${count}）`
  return ''
}

export function canDeleteJiraTodo(todo: Todo): boolean {
  if (todo.jira_key) return !todo.jira_gateway
  return ['unlinked', 'failed'].includes(todo.sync_state)
}
