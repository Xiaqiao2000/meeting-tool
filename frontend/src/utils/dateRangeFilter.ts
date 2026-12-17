import type { DateFilterBy, DateFilterPreset, WorkItemListQuery } from '@/api/types'

export interface UnifiedDateFilterState {
  dateBy: DateFilterBy
  preset: DateFilterPreset
  customFrom: string
  customTo: string
}

export const DATE_BY_OPTIONS: ReadonlyArray<{ value: DateFilterBy; label: string }> = [
  { value: 'period', label: '工作周期' },
  { value: 'created', label: '创建日期' },
  { value: 'due', label: '截止日期' },
  { value: 'completed', label: '完成日期' },
  { value: 'unscheduled', label: '无排期' }
]

export const DATE_PRESET_OPTIONS: ReadonlyArray<{ value: DateFilterPreset; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'today', label: '今天' },
  { value: 'this_week', label: '本周' },
  { value: 'last_week', label: '上周' },
  { value: 'this_month', label: '本月' },
  { value: 'last_month', label: '上月' },
  { value: 'this_quarter', label: '本季度' },
  { value: 'last_quarter', label: '上季度' },
  { value: 'this_year', label: '本年度' },
  { value: '7d', label: '近7天' },
  { value: '30d', label: '近30天' },
  { value: 'custom', label: '自定义' }
]

const VALID_DATE_BY = new Set<DateFilterBy>(['period', 'created', 'due', 'completed', 'unscheduled'])
const VALID_PRESETS = new Set<DateFilterPreset>([
  'all',
  'today',
  'this_week',
  'last_week',
  'this_month',
  'last_month',
  'this_quarter',
  'last_quarter',
  'this_year',
  '7d',
  '30d',
  'custom'
])
const ISO_DAY_RE = /^\d{4}-\d{2}-\d{2}$/

export function defaultDateFilterState(): UnifiedDateFilterState {
  return {
    dateBy: 'period',
    preset: 'all',
    customFrom: '',
    customTo: ''
  }
}

export function normalizeIsoDay(value: string | null | undefined): string {
  if (!value) return ''
  const s = String(value).trim().slice(0, 10)
  if (!ISO_DAY_RE.test(s) || s < '1000-01-01' || s >= '9999-12-31') return ''
  const day = new Date(s + 'T00:00:00Z')
  return Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === s ? s : ''
}

/**
 * Convert an ISO timestamp (potentially carrying UTC/offset such as `Z` or `+00:00`)
 * or plain date string into an `Asia/Shanghai` natural calendar day (`YYYY-MM-DD`).
 */
export function toBeijingNaturalDay(value: string | null | undefined): string {
  if (!value) return ''
  const raw = String(value).trim()
  if (!raw) return ''
  if (ISO_DAY_RE.test(raw)) return raw
  // If timestamp carries an explicit timezone designator (`Z` or `±HH:MM` / `±HHMM`), convert instant to Asia/Shanghai
  if (/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw)) {
    const parsed = new Date(raw)
    if (!Number.isNaN(parsed.getTime())) {
      return beijingTodayIso(parsed)
    }
  }
  const head = raw.slice(0, 10)
  return ISO_DAY_RE.test(head) ? head : ''
}

export function beijingTodayIso(now: Date = new Date()): string {
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit'
    }).formatToParts(now)
    const y = parts.find((p) => p.type === 'year')?.value
    const m = parts.find((p) => p.type === 'month')?.value
    const d = parts.find((p) => p.type === 'day')?.value
    if (y && m && d) return `${y}-${m}-${d}`
  } catch {
    // Fallback to local time if Intl timezone unavailable
  }
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function makeUtcDate(isoDay: string): Date {
  const [y, m, d] = isoDay.split('-').map(Number)
  return new Date(Date.UTC(y, (m || 1) - 1, d || 1, 12, 0, 0))
}

function formatUtcDate(date: Date): string {
  const y = date.getUTCFullYear()
  const m = String(date.getUTCMonth() + 1).padStart(2, '0')
  const d = String(date.getUTCDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function shiftIsoDay(isoDay: string, deltaDays: number): string {
  const dt = makeUtcDate(isoDay)
  dt.setUTCDate(dt.getUTCDate() + deltaDays)
  return formatUtcDate(dt)
}

export function lastDayOfMonth(year: number, month1Based: number): string {
  const dt = new Date(Date.UTC(year, month1Based, 0, 12, 0, 0))
  return formatUtcDate(dt)
}

export function resolvePresetDateRange(
  preset: DateFilterPreset,
  customFrom = '',
  customTo = '',
  todayIso: string = beijingTodayIso()
): { date_from: string; date_to: string } {
  const [year, month] = todayIso.split('-').map(Number)
  const dt = makeUtcDate(todayIso)
  // Monday = 0 .. Sunday = 6
  const mondayOffset = (dt.getUTCDay() + 6) % 7

  switch (preset) {
    case 'all':
      return { date_from: '', date_to: '' }
    case 'today':
      return { date_from: todayIso, date_to: todayIso }
    case 'this_week': {
      const start = shiftIsoDay(todayIso, -mondayOffset)
      const end = shiftIsoDay(start, 6)
      return { date_from: start, date_to: end }
    }
    case 'last_week': {
      const start = shiftIsoDay(todayIso, -mondayOffset - 7)
      const end = shiftIsoDay(start, 6)
      return { date_from: start, date_to: end }
    }
    case 'this_month': {
      const mStr = String(month).padStart(2, '0')
      return {
        date_from: `${year}-${mStr}-01`,
        date_to: lastDayOfMonth(year, month)
      }
    }
    case 'last_month': {
      const prevYear = month === 1 ? year - 1 : year
      const prevMonth = month === 1 ? 12 : month - 1
      const mStr = String(prevMonth).padStart(2, '0')
      return {
        date_from: `${prevYear}-${mStr}-01`,
        date_to: lastDayOfMonth(prevYear, prevMonth)
      }
    }
    case 'this_quarter': {
      const q = Math.floor((month - 1) / 3) + 1
      const startMonth = (q - 1) * 3 + 1
      const endMonth = q * 3
      return {
        date_from: `${year}-${String(startMonth).padStart(2, '0')}-01`,
        date_to: lastDayOfMonth(year, endMonth)
      }
    }
    case 'last_quarter': {
      const curQ = Math.floor((month - 1) / 3) + 1
      const prevYear = curQ === 1 ? year - 1 : year
      const prevQ = curQ === 1 ? 4 : curQ - 1
      const startMonth = (prevQ - 1) * 3 + 1
      const endMonth = prevQ * 3
      return {
        date_from: `${prevYear}-${String(startMonth).padStart(2, '0')}-01`,
        date_to: lastDayOfMonth(prevYear, endMonth)
      }
    }
    case 'this_year':
      return {
        date_from: `${year}-01-01`,
        date_to: `${year}-12-31`
      }
    case '7d':
      return {
        date_from: shiftIsoDay(todayIso, -6),
        date_to: todayIso
      }
    case '30d':
      return {
        date_from: shiftIsoDay(todayIso, -29),
        date_to: todayIso
      }
    case 'custom': {
      const from = normalizeIsoDay(customFrom)
      const to = normalizeIsoDay(customTo)
      if (from && to && from > to) {
        return { date_from: to, date_to: from }
      }
      return { date_from: from, date_to: to }
    }
    default:
      return { date_from: '', date_to: '' }
  }
}

export function isDateFilterActive(state: UnifiedDateFilterState): boolean {
  if (state.dateBy === 'unscheduled') return true
  if (state.preset === 'all') return false
  if (state.preset === 'custom') {
    return Boolean(normalizeIsoDay(state.customFrom) || normalizeIsoDay(state.customTo))
  }
  return true
}

export function isCompletedDateFilterActive(state: UnifiedDateFilterState): boolean {
  return state.dateBy === 'completed' && isDateFilterActive(state)
}

export function toWorkItemDateQuery(
  state: UnifiedDateFilterState,
  todayIso: string = beijingTodayIso()
): Pick<WorkItemListQuery, 'date_by' | 'date_from' | 'date_to'> {
  if (!isDateFilterActive(state)) return {}
  if (state.dateBy === 'unscheduled') {
    return { date_by: 'unscheduled' }
  }
  const { date_from, date_to } = resolvePresetDateRange(
    state.preset,
    state.customFrom,
    state.customTo,
    todayIso
  )
  if (!date_from && !date_to) return {}
  return {
    date_by: state.dateBy,
    date_from: date_from || undefined,
    date_to: date_to || undefined
  }
}

export function dateFilterSummaryLabel(
  state: UnifiedDateFilterState,
  todayIso: string = beijingTodayIso()
): string {
  if (!isDateFilterActive(state)) return ''
  if (state.dateBy === 'unscheduled') return '无排期任务'
  const byLabel = DATE_BY_OPTIONS.find((o) => o.value === state.dateBy)?.label || '工作周期'
  const presetLabel = DATE_PRESET_OPTIONS.find((o) => o.value === state.preset)?.label || ''
  const { date_from, date_to } = resolvePresetDateRange(
    state.preset,
    state.customFrom,
    state.customTo,
    todayIso
  )
  const rangeStr =
    date_from && date_to
      ? date_from === date_to
        ? date_from
        : `${date_from} ~ ${date_to}`
      : date_from
        ? `${date_from} 起`
        : date_to
          ? `截至 ${date_to}`
          : ''
  if (state.preset === 'custom') {
    return `${byLabel}：${rangeStr}`
  }
  return `${byLabel} · ${presetLabel}${rangeStr ? `（${rangeStr}）` : ''}`
}

export function parseDateFilterFromQuery(
  query: Record<string, unknown>,
  prefix = ''
): UnifiedDateFilterState {
  const keyBy = prefix ? `${prefix}date_by` : 'date_by'
  const keyPreset = prefix ? `${prefix}date_preset` : 'date_preset'
  const keyFrom = prefix ? `${prefix}date_from` : 'date_from'
  const keyTo = prefix ? `${prefix}date_to` : 'date_to'

  const rawBy = typeof query[keyBy] === 'string' ? (query[keyBy] as string) : ''
  const rawPreset = typeof query[keyPreset] === 'string' ? (query[keyPreset] as string) : ''
  const rawFrom = typeof query[keyFrom] === 'string' ? normalizeIsoDay(query[keyFrom] as string) : ''
  const rawTo = typeof query[keyTo] === 'string' ? normalizeIsoDay(query[keyTo] as string) : ''

  const dateBy: DateFilterBy = VALID_DATE_BY.has(rawBy as DateFilterBy)
    ? (rawBy as DateFilterBy)
    : 'period'

  if (dateBy === 'unscheduled') {
    return { dateBy: 'unscheduled', preset: 'all', customFrom: '', customTo: '' }
  }

  let preset: DateFilterPreset = 'all'
  if (VALID_PRESETS.has(rawPreset as DateFilterPreset)) {
    preset = rawPreset as DateFilterPreset
  } else if (rawFrom || rawTo) {
    preset = 'custom'
  }

  return {
    dateBy,
    preset,
    customFrom: preset === 'custom' ? rawFrom : '',
    customTo: preset === 'custom' ? rawTo : ''
  }
}

export function serializeDateFilterToQuery(
  state: UnifiedDateFilterState,
  prefix = ''
): Record<string, string> {
  const keyBy = prefix ? `${prefix}date_by` : 'date_by'
  const keyPreset = prefix ? `${prefix}date_preset` : 'date_preset'
  const keyFrom = prefix ? `${prefix}date_from` : 'date_from'
  const keyTo = prefix ? `${prefix}date_to` : 'date_to'

  const out: Record<string, string> = {}
  if (state.dateBy === 'unscheduled') {
    out[keyBy] = 'unscheduled'
    return out
  }
  if (!isDateFilterActive(state)) {
    return out
  }
  out[keyBy] = state.dateBy
  out[keyPreset] = state.preset
  if (state.preset === 'custom') {
    const from = normalizeIsoDay(state.customFrom)
    const to = normalizeIsoDay(state.customTo)
    if (from) out[keyFrom] = from
    if (to) out[keyTo] = to
  }
  return out
}

export interface LocalDateMatchableTask {
  start_date?: string | null
  end_date?: string | null
  due_date?: string | null
  created_at?: string | null
  completed_at?: string | null
  status?: string
  done?: boolean
}

export function matchesLocalTaskDateFilter(
  task: LocalDateMatchableTask,
  state: UnifiedDateFilterState,
  todayIso: string = beijingTodayIso()
): boolean {
  const start = normalizeIsoDay(task.start_date)
  const end = normalizeIsoDay('due_date' in task ? task.due_date : task.end_date)

  if (state.dateBy === 'unscheduled') {
    return !start && !end
  }
  if (!isDateFilterActive(state)) {
    return true
  }

  const { date_from, date_to } = resolvePresetDateRange(
    state.preset,
    state.customFrom,
    state.customTo,
    todayIso
  )
  if (!date_from && !date_to) return true

  const inPointBounds = (day: string): boolean => {
    if (!day) return false
    if (date_from && day < date_from) return false
    if (date_to && day > date_to) return false
    return true
  }

  if (state.dateBy === 'created') {
    return inPointBounds(toBeijingNaturalDay(task.created_at))
  }
  if (state.dateBy === 'due') {
    return inPointBounds(end)
  }
  if (state.dateBy === 'completed') {
    const isDone = task.status ? task.status === 'done' : task.done ?? Boolean(task.completed_at)
    if (!isDone) return false
    return inPointBounds(toBeijingNaturalDay(task.completed_at))
  }

  // period: planned [start, end] intersection with [date_from, date_to]; single end treated as single day; neither -> false
  if (!start && !end) return false
  const rawStart = start || end
  const rawEnd = end || start
  const lo = rawStart <= rawEnd ? rawStart : rawEnd
  const hi = rawStart <= rawEnd ? rawEnd : rawStart
  if (date_from && hi < date_from) return false
  if (date_to && lo > date_to) return false
  return true
}
