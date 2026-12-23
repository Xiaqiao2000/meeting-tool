import { beijingTodayIso, shiftIsoDay } from './dateRangeFilter.ts'

export { beijingTodayIso }

export interface WorkItemStatusLike {
  status?: string | null
  done?: boolean | null
  overdue?: boolean | null
  end_date?: string | null
  due_date?: string | null
  block_reason?: string | null
}

const YMD_PREFIX_RE = /^(\d{4})-(\d{2})-(\d{2})/

export function parseYmdUtc(dateStr: string | null | undefined): number | null {
  if (!dateStr) return null
  const m = YMD_PREFIX_RE.exec(dateStr.trim())
  if (!m) return null
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
}

export function addDaysIso(isoDate: string, days: number): string {
  const day = YMD_PREFIX_RE.exec(isoDate.trim())?.[0]
  return day ? shiftIsoDay(day, days) : isoDate
}

export function diffDaysIso(
  fromIso: string | null | undefined,
  toIso: string | null | undefined
): number | null {
  const t1 = parseYmdUtc(fromIso)
  const t2 = parseYmdUtc(toIso)
  if (t1 === null || t2 === null) return null
  return Math.round((t2 - t1) / 86400000)
}

export function workItemDueDate(item: WorkItemStatusLike): string | null {
  const raw = item.end_date || item.due_date || null
  if (!raw) return null
  const trimmed = raw.trim()
  return trimmed ? trimmed.slice(0, 10) : null
}

/** 已完成优先：status === 'done' 或 done === true 均视为已完成。 */
export function isWorkItemDone(item: WorkItemStatusLike): boolean {
  return item.status === 'done' || Boolean(item.done)
}

/** 北京时间口径：已完成永不逾期；未完成时 overdue 标记为真或截止日期早于 refDay 均算逾期。 */
export function isWorkItemOverdue(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso()
): boolean {
  if (isWorkItemDone(item)) return false
  if (item.overdue) return true
  const due = workItemDueDate(item)
  return Boolean(due && due < refDay)
}

export function isWorkItemBlocked(item: WorkItemStatusLike): boolean {
  return !isWorkItemDone(item) && Boolean(item.block_reason && item.block_reason.trim())
}

export function workItemDaysUntilDue(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso()
): number | null {
  if (isWorkItemDone(item)) return null
  const due = workItemDueDate(item)
  if (!due) return null
  return diffDaysIso(refDay, due)
}

export function isWorkItemDueSoon(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso(),
  windowDays = 3
): boolean {
  if (isWorkItemDone(item) || isWorkItemOverdue(item, refDay)) return false
  const due = workItemDueDate(item)
  if (!due) return false
  const endDay = addDaysIso(refDay, windowDays)
  return due >= refDay && due <= endDay
}

export function isWorkItemUnscheduled(item: WorkItemStatusLike): boolean {
  return !isWorkItemDone(item) && !workItemDueDate(item)
}

export function isWorkItemNormalOpen(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso()
): boolean {
  return (
    !isWorkItemDone(item) &&
    !isWorkItemOverdue(item, refDay) &&
    !isWorkItemBlocked(item) &&
    !isWorkItemDueSoon(item, refDay)
  )
}

export function isWorkItemBlockedOnly(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso()
): boolean {
  return isWorkItemBlocked(item) && !isWorkItemOverdue(item, refDay)
}

export function isWorkItemDueSoonOnly(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso(),
  windowDays = 3
): boolean {
  return isWorkItemDueSoon(item, refDay, windowDays) && !isWorkItemBlocked(item)
}

export function workItemPriorityRank(
  item: WorkItemStatusLike,
  refDay: string = beijingTodayIso()
): number {
  if (isWorkItemDone(item)) return 4
  if (isWorkItemOverdue(item, refDay)) return 0
  if (isWorkItemBlocked(item)) return 1
  if (isWorkItemDueSoon(item, refDay)) return 2
  return 3
}
