import type { JiraCreateOptions, Todo } from '@/api/types'

export interface JiraSystemOption {
  systemId: string
  systemName: string
}

export type JiraCatalogState = 'loading' | 'ready' | 'unconfigured' | 'empty' | 'error'

export interface EventJiraSystemResolution {
  matchedId: string
  status: 'matched' | 'missing' | 'unmatched' | 'ambiguous' | 'loading'
  matchedBy?: 'id' | 'name' | 'composite' | 'raw_id'
  sourceSystem: string
  hint: string
}

export type JiraGatewayField =
  | 'start_date'
  | 'end_date'
  | 'project_key'
  | 'assignee'
  | 'category'
  | 'estimate_hours'

export type JiraGatewayFieldErrors = Partial<Record<JiraGatewayField, string>>

export const JIRA_DATE_LABELS = { start_date: '开始日期', end_date: '截止日期' } as const
export type JiraDateField = keyof typeof JIRA_DATE_LABELS
export const JIRA_DATE_FIELDS = ['start_date', 'end_date'] as const
export const JIRA_DATE_RANGE_ERROR = '截止日期不能早于开始日期'
export const EVENT_DEFAULT_CATEGORY = '脚本开发'

export function normalizeEventSystemText(raw: string | null | undefined): string {
  return typeof raw === 'string' ? raw.trim() : ''
}

export function isValidJiraProjectKey(raw: string | null | undefined): boolean {
  const key = (raw ?? '').trim().toUpperCase()
  return Boolean(key && key.length <= 98 && /^[A-Z][A-Z0-9_]*$/.test(key))
}

export function isValidJiraEstimateHours(raw: string | null | undefined): boolean {
  const hours = (raw ?? '').trim()
  return !hours || (hours.length <= 16 && /^[0-9]+(?:\.[0-9]+)?$/.test(hours) && /[1-9]/.test(hours))
}

function normLabel(value: string): string {
  return value.trim().replace(/\s+/g, ' ').toLowerCase()
}

function compactLabel(value: string): string {
  return value.trim().toLowerCase().replace(/[\s()（）\-_/·:：]+/g, '')
}

/**
 * 将事件 `system` 与 JiraSystemPicker 投产系统目录做确定性匹配：
 * - 优先按系统 ID（不区分大小写）或系统名称唯一匹配，兼容「名称(ID)」等组合格式；
 * - 缺失、未匹配或匹配不唯一时返回空串，绝不为事件静默回填 YWFW。
 */
export function resolveEventJiraSystem(
  eventSystem: string | null | undefined,
  systems: readonly JiraSystemOption[],
  catalogState: JiraCatalogState
): EventJiraSystemResolution {
  const raw = normalizeEventSystemText(eventSystem)
  if (!raw) {
    return {
      matchedId: '',
      status: 'missing',
      sourceSystem: '',
      hint: '当前事件未标明系统，请从下拉选择系统 ID'
    }
  }
  if (catalogState === 'loading') {
    return {
      matchedId: '',
      status: 'loading',
      sourceSystem: raw,
      hint: `正在匹配事件系统「${raw}」…`
    }
  }
  if (systems.length > 0) {
    const needle = normLabel(raw)
    const idMatches = systems.filter((s) => s.systemId.trim().toLowerCase() === needle)
    if (idMatches.length === 1) {
      return {
        matchedId: idMatches[0].systemId.trim(),
        status: 'matched',
        matchedBy: 'id',
        sourceSystem: raw,
        hint: ''
      }
    }
    if (idMatches.length > 1) {
      return {
        matchedId: '',
        status: 'ambiguous',
        sourceSystem: raw,
        hint: `事件系统「${raw}」匹配到多个目录项，请从下拉选择`
      }
    }

    const nameMatches = systems.filter((s) => normLabel(s.systemName) === needle)
    if (nameMatches.length === 1) {
      return {
        matchedId: nameMatches[0].systemId.trim(),
        status: 'matched',
        matchedBy: 'name',
        sourceSystem: raw,
        hint: ''
      }
    }
    if (nameMatches.length > 1) {
      return {
        matchedId: '',
        status: 'ambiguous',
        sourceSystem: raw,
        hint: `事件系统「${raw}」对应多个系统 ID，请从下拉确认`
      }
    }

    const compactNeedle = compactLabel(raw)
    if (compactNeedle) {
      const compositeMatches = systems.filter((s) => {
        const id = s.systemId.trim()
        const name = s.systemName.trim()
        if (!id || !name) return false
        const cId = compactLabel(id)
        const cName = compactLabel(name)
        return compactNeedle === cName + cId || compactNeedle === cId + cName
      })
      if (compositeMatches.length === 1) {
        return {
          matchedId: compositeMatches[0].systemId.trim(),
          status: 'matched',
          matchedBy: 'composite',
          sourceSystem: raw,
          hint: ''
        }
      }
      if (compositeMatches.length > 1) {
        return {
          matchedId: '',
          status: 'ambiguous',
          sourceSystem: raw,
          hint: `事件系统「${raw}」对应多个系统 ID，请从下拉确认`
        }
      }
    }

    return {
      matchedId: '',
      status: 'unmatched',
      sourceSystem: raw,
      hint: `事件系统「${raw}」未唯一匹配目录，请从下拉选择`
    }
  }

  // 目录未配置/为空/加载失败时，仅当事件 system 本身已是严格大写系统 ID 格式才预填，不静默回填 YWFW
  if (raw.length <= 98 && /^[A-Z][A-Z0-9_]*$/.test(raw)) {
    return {
      matchedId: raw,
      status: 'matched',
      matchedBy: 'raw_id',
      sourceSystem: raw,
      hint: ''
    }
  }
  return {
    matchedId: '',
    status: 'unmatched',
    sourceSystem: raw,
    hint: `事件系统「${raw}」无法自动映射系统 ID，请手动输入或重试加载系统清单`
  }
}

export function computeProjectJiraMembers(
  projects: readonly { id: number; name?: string; reporter: string; followers?: string[] }[],
  store: {
    personOf: (id: string) => { active: boolean; role: string } | undefined
    filterSelectableMemberIds: (ids: string[]) => string[]
  }
): { projectNames: Record<number, string>; members: Record<number, string[]> } {
  const projectNames: Record<number, string> = {}
  const members: Record<number, string[]> = {}
  for (const p of projects) {
    projectNames[p.id] = p.name || ''
    members[p.id] = store.filterSelectableMemberIds(
      [...new Set([p.reporter, ...(p.followers || [])])].filter(
        (id) => Boolean(id && store.personOf(id)?.active && store.personOf(id)?.role !== 'pending')
      )
    )
  }
  return { projectNames, members }
}

export interface ValidateJiraGatewayRowInput {
  title: string
  isEvent: boolean
  defaultProjectKey: string
  categories: readonly string[]
  allowedMembers: readonly string[]
  existingStartDate?: string | null
  existingEndDate?: string | null
  draft: {
    project_key?: string
    category?: string
    assignee?: string
    estimate_hours?: string
    start_date?: string | null
    end_date?: string | null
  }
  description?: string
  includeDatesInOptions?: boolean
}

export interface ValidateJiraGatewayRowResult {
  ok: boolean
  errors: JiraGatewayFieldErrors
  firstField: JiraGatewayField | null
  firstToast: string
  option?: JiraCreateOptions
}

/**
 * 统一的网关 Jira 建单行校验与 payload 构造（供转 Jira 弹窗、AI 批量拆解、报告单项建单共用）。
 * - 普通待办允许空白系统 ID 回落到 defaultProjectKey；
 * - 事件整改绝不静默回填 YWFW/defaultProjectKey，未选或格式不对时阻断提交。
 */
export function validateJiraGatewayRow(input: ValidateJiraGatewayRowInput): ValidateJiraGatewayRowResult {
  const errs: JiraGatewayFieldErrors = {}
  let firstField: JiraGatewayField | null = null
  let firstToast = ''
  const titleLabel = input.title.trim() || '当前事项'

  const setErr = (field: JiraGatewayField, errText: string, toastText: string) => {
    errs[field] = errText
    if (!firstField) {
      firstField = field
      firstToast = toastText
    }
  }

  const existing: Record<JiraDateField, string> = {
    start_date: (input.existingStartDate || '').trim(),
    end_date: (input.existingEndDate || '').trim()
  }
  const draftDates: Record<JiraDateField, string> = {
    start_date: (input.draft.start_date || '').trim(),
    end_date: (input.draft.end_date || '').trim()
  }

  const start = existing.start_date || draftDates.start_date
  const end = existing.end_date || draftDates.end_date
  for (const field of JIRA_DATE_FIELDS) {
    if (existing[field]) continue
    const value = draftDates[field]
    if (!value) {
      setErr(field, '请选择' + JIRA_DATE_LABELS[field], `「${titleLabel}」请选择${JIRA_DATE_LABELS[field]}`)
    } else if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      setErr(field, JIRA_DATE_LABELS[field] + '格式无效', `「${titleLabel}」${JIRA_DATE_LABELS[field]}格式无效`)
    }
  }
  if (start && end && start > end) {
    const targetField: JiraDateField = existing.end_date ? 'start_date' : 'end_date'
    setErr(targetField, JIRA_DATE_RANGE_ERROR, `「${titleLabel}」${JIRA_DATE_RANGE_ERROR}`)
  }

  const rawKey = (input.draft.project_key ?? '').trim().toUpperCase()
  const projectKey = input.isEvent ? rawKey : rawKey || input.defaultProjectKey.trim().toUpperCase()
  if (!projectKey) {
    setErr('project_key', '请选择系统ID', `请为「${titleLabel}」选择投产系统`)
  } else if (!isValidJiraProjectKey(projectKey)) {
    setErr('project_key', '需大写字母开头（字母/数字/下划线）', `「${titleLabel}」的系统ID格式不正确`)
  }

  const selectedAssignee = (input.draft.assignee ?? '').trim()
  if (!selectedAssignee || !input.allowedMembers.includes(selectedAssignee)) {
    setErr(
      'assignee',
      input.allowedMembers.length
        ? '请选择项目汇报人或跟进人中的在用人员'
        : '该项目暂无在用成员，请先维护项目在用成员',
      input.allowedMembers.length
        ? `请为「${titleLabel}」选择项目汇报人或跟进人中的在用人员作为经办人`
        : `「${titleLabel}」所属项目暂无在用成员，请先维护项目在用成员`
    )
  }

  const category = (input.draft.category ?? '').trim()
  if (!category || !input.categories.includes(category)) {
    setErr('category', '请选择运维支持分类', `请为「${titleLabel}」选择运维支持分类`)
  }

  const hours = (input.draft.estimate_hours ?? '').trim()
  if (!isValidJiraEstimateHours(hours)) {
    setErr('estimate_hours', '请填大于 0 的数字，或留空默认 2', `「${titleLabel}」预估工时请填写大于零的小时数`)
  }

  if (Object.keys(errs).length > 0) {
    return { ok: false, errors: errs, firstField, firstToast }
  }

  const option: JiraCreateOptions = {
    project_key: projectKey,
    assignee: selectedAssignee,
    category,
    estimate_hours: hours
  }
  for (const field of JIRA_DATE_FIELDS) {
    if (!existing[field] && draftDates[field]) {
      option[field] = draftDates[field]
    } else if (input.includeDatesInOptions && (existing[field] || draftDates[field])) {
      option[field] = existing[field] || draftDates[field]
    }
  }
  if (input.description?.trim()) {
    option.description = input.description.trim()
  }

  return { ok: true, errors: {}, firstField: null, firstToast: '', option }
}

/**
 * 判断待办是否处于未关联 Jira 且未进入同步/异常队列的可首次建单状态。
 */
export function isTodoJiraUnlinked(todo: Pick<Todo, 'jira_key' | 'sync_state'>): boolean {
  return !todo.jira_key && (!todo.sync_state || todo.sync_state === 'unlinked')
}

/** Only ordinary gateway creates with an unknown outcome can be reconciled here. */
export function needsVerification(todo: Partial<Todo> & { item_kind?: string }): boolean {
  return Boolean(todo.milestone_id && (!todo.item_kind || todo.item_kind === 'todo') &&
    todo.jira_gateway && todo.sync_state === 'uncertain' && !todo.jira_key)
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
