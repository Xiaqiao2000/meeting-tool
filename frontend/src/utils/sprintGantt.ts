import { addDaysIso, diffDaysIso, parseYmdUtc } from './workItemStatus.ts'
import type {
  SprintDailyBucket,
  SprintProject,
  SprintRiskLevel,
  SprintTaskItem
} from '../api/types.ts'

export type GanttZoom = 'day' | 'week'

export interface GanttDayTick {
  iso: string
  dayNum: number
  weekday: number
  weekdayLabel: string
  isWeekend: boolean
  isToday: boolean
  isMonthStart: boolean
  monthLabel: string
}

export interface GanttMonthSpan {
  key: string
  label: string
  days: number
  widthPx: number
}

export interface GanttTimelineWindow {
  startIso: string
  endIso: string
  totalDays: number
  dayWidthPx: number
  totalWidthPx: number
  todayOffsetPx: number | null
  days: GanttDayTick[]
  months: GanttMonthSpan[]
}

export interface GanttBarGeometry {
  leftPx: number
  widthPx: number
  overdueLeftPx: number | null
  overdueWidthPx: number
  clampedLeft: boolean
  clampedRight: boolean
}

export interface RiskMeta {
  label: string
  shortLabel: string
  color: string
  bg: string
  border: string
  barBg: string
  barBorder: string
}

const WEEKDAY_ZH = ['日', '一', '二', '三', '四', '五', '六']

export const RISK_RANK: Record<SprintRiskLevel, number> = {
  red: 0,
  orange: 1,
  yellow: 2,
  green: 3,
  done: 4
}

export const BUCKET_ORDER: SprintDailyBucket[] = [
  'overdue',
  'blocked',
  'today',
  'later',
  'yesterday_done'
]

export function riskMeta(level: SprintRiskLevel): RiskMeta {
  switch (level) {
    case 'red':
      return {
        label: '高风险（逾期/超目标）',
        shortLabel: '高风险',
        color: '#cf1322',
        bg: '#fff2f0',
        border: '#ffccc7',
        barBg: '#ff4d4f',
        barBorder: '#cf1322'
      }
    case 'orange':
      return {
        label: '阻塞卡点',
        shortLabel: '阻塞',
        color: '#d46b08',
        bg: '#fff7e6',
        border: '#ffd591',
        barBg: '#fa8c16',
        barBorder: '#d46b08'
      }
    case 'yellow':
      return {
        label: '临期/滞后',
        shortLabel: '临期',
        color: '#ad8b00',
        bg: '#fffbe6',
        border: '#ffe58f',
        barBg: '#faad14',
        barBorder: '#d48806'
      }
    case 'done':
      return {
        label: '已完成',
        shortLabel: '已完成',
        color: '#86909c',
        bg: '#f2f3f5',
        border: '#e5e6eb',
        barBg: '#c9cdd4',
        barBorder: '#86909c'
      }
    default:
      return {
        label: '进展正常',
        shortLabel: '正常',
        color: '#389e0d',
        bg: '#f6ffed',
        border: '#b7eb8f',
        barBg: '#52c41a',
        barBorder: '#389e0d'
      }
  }
}

export function formatTargetDelta(daysToTarget: number | null): string {
  if (daysToTarget === null || daysToTarget === undefined) return '未设目标日'
  if (daysToTarget < 0) return `超目标 ${Math.abs(daysToTarget)} 天`
  if (daysToTarget === 0) return '今日冲刺截止'
  return `距目标 ${daysToTarget} 天`
}

export function itemKindLabel(item: Pick<SprintTaskItem, 'item_kind' | 'plan'>): string {
  if (item.item_kind === 'short_remediation' || item.plan === 'short') return '短期整改'
  if (item.item_kind === 'long_remediation' || item.plan === 'long') return '长期整改'
  return '待办'
}

export function computeTimelineWindow(
  projects: SprintProject[],
  todayIso: string,
  zoom: GanttZoom
): GanttTimelineWindow {
  const dayWidthPx = zoom === 'day' ? 36 : 16
  const minDays = zoom === 'day' ? 18 : 35
  const clampMin = addDaysIso(todayIso, -60)
  const clampMax = addDaysIso(todayIso, 120)

  const dates: string[] = [todayIso]
  for (const p of projects) {
    if (p.target_date) dates.push(p.target_date)
    for (const g of p.groups) {
      if (g.start_date) dates.push(g.start_date)
      if (g.end_date) dates.push(g.end_date)
      for (const item of g.items) {
        if (item.visual_start_date) dates.push(item.visual_start_date)
        if (item.visual_end_date) dates.push(item.visual_end_date)
      }
    }
  }

  let earliest = todayIso
  let latest = todayIso
  for (const d of dates) {
    if (d < earliest) earliest = d
    if (d > latest) latest = d
  }

  let startIso = addDaysIso(earliest, -3)
  let endIso = addDaysIso(latest, 5)
  if (startIso < clampMin) startIso = clampMin
  if (endIso > clampMax) endIso = clampMax
  if (startIso > addDaysIso(todayIso, -3)) startIso = addDaysIso(todayIso, -3)
  if (endIso < addDaysIso(todayIso, 10)) endIso = addDaysIso(todayIso, 10)

  const currentSpan = (diffDaysIso(startIso, endIso) ?? 0) + 1
  if (currentSpan < minDays) {
    endIso = addDaysIso(startIso, minDays - 1)
  }

  const totalDays = (diffDaysIso(startIso, endIso) ?? 0) + 1
  const days: GanttDayTick[] = []
  const months: GanttMonthSpan[] = []

  for (let i = 0; i < totalDays; i++) {
    const iso = addDaysIso(startIso, i)
    const utcMs = parseYmdUtc(iso) ?? 0
    const dt = new Date(utcMs)
    const year = dt.getUTCFullYear()
    const month = dt.getUTCMonth() + 1
    const dayNum = dt.getUTCDate()
    const weekday = dt.getUTCDay()
    const monthKey = `${year}-${String(month).padStart(2, '0')}`
    const monthLabel = `${year}年${month}月`

    days.push({
      iso,
      dayNum,
      weekday,
      weekdayLabel: WEEKDAY_ZH[weekday] || '',
      isWeekend: weekday === 0 || weekday === 6,
      isToday: iso === todayIso,
      isMonthStart: dayNum === 1 || i === 0,
      monthLabel
    })

    const lastMonth = months[months.length - 1]
    if (lastMonth && lastMonth.key === monthKey) {
      lastMonth.days += 1
      lastMonth.widthPx = lastMonth.days * dayWidthPx
    } else {
      months.push({
        key: monthKey,
        label: monthLabel,
        days: 1,
        widthPx: dayWidthPx
      })
    }
  }

  const todayIdx = diffDaysIso(startIso, todayIso)
  const todayOffsetPx =
    todayIdx !== null && todayIdx >= 0 && todayIdx < totalDays
      ? todayIdx * dayWidthPx + Math.floor(dayWidthPx / 2)
      : null

  return {
    startIso,
    endIso,
    totalDays,
    dayWidthPx,
    totalWidthPx: totalDays * dayWidthPx,
    todayOffsetPx,
    days,
    months
  }
}

export function dateOffsetPx(
  iso: string | null | undefined,
  windowStartIso: string,
  totalDays: number,
  dayWidthPx: number,
  align: 'start' | 'center' | 'end' = 'center'
): number | null {
  if (!iso) return null
  const idx = diffDaysIso(windowStartIso, iso)
  if (idx === null || idx < 0 || idx >= totalDays) return null
  if (align === 'start') return idx * dayWidthPx
  if (align === 'end') return (idx + 1) * dayWidthPx
  return idx * dayWidthPx + Math.floor(dayWidthPx / 2)
}

export function computeBarGeometry(
  startIso: string | null | undefined,
  endIso: string | null | undefined,
  windowStartIso: string,
  totalDays: number,
  dayWidthPx: number,
  todayIso: string,
  isOverdue: boolean
): GanttBarGeometry | null {
  if (!startIso || !endIso) return null
  const rawStartIdx = diffDaysIso(windowStartIso, startIso)
  const rawEndIdx = diffDaysIso(windowStartIso, endIso)
  if (rawStartIdx === null || rawEndIdx === null) return null

  const low = Math.min(rawStartIdx, rawEndIdx)
  const high = Math.max(rawStartIdx, rawEndIdx)
  const clampedStart = Math.max(0, Math.min(totalDays - 1, low))
  const clampedEnd = Math.max(0, Math.min(totalDays - 1, high))

  const clampedLeft = low < 0
  const clampedRight = high >= totalDays
  if (high < 0 || low >= totalDays) {
    // Still render an edge indicator pill if overdue up to today inside window
    if (!isOverdue) return null
  }

  const leftPx = clampedStart * dayWidthPx + 2
  const spanDays = Math.max(1, clampedEnd - clampedStart + 1)
  const widthPx = high < 0 && isOverdue
    ? Math.min(24, Math.max(12, dayWidthPx - 6))
    : Math.max(Math.min(dayWidthPx - 4, 18), spanDays * dayWidthPx - 4)

  let overdueLeftPx: number | null = null
  let overdueWidthPx = 0
  if (isOverdue) {
    const todayIdx = diffDaysIso(windowStartIso, todayIso)
    if (todayIdx !== null && todayIdx > high) {
      if (high < 0) {
        const rightEdge = Math.min(totalDays, todayIdx + 1) * dayWidthPx - 2
        overdueLeftPx = leftPx + widthPx
        overdueWidthPx = Math.max(0, rightEdge - overdueLeftPx)
      } else {
        const trailStart = Math.max(0, high + 1)
        const trailEnd = Math.min(totalDays - 1, todayIdx)
        if (trailEnd >= trailStart) {
          overdueLeftPx = trailStart * dayWidthPx
          overdueWidthPx = Math.max(4, (trailEnd - trailStart + 1) * dayWidthPx - 2)
        }
      }
    }
  }

  return {
    leftPx,
    widthPx,
    overdueLeftPx,
    overdueWidthPx,
    clampedLeft,
    clampedRight
  }
}

export function defaultExpandedGroupIds(projects: SprintProject[]): Set<string> {
  const expanded = new Set<string>()
  for (const p of projects) {
    const risky = p.groups.filter((g) => g.stats.red > 0 || g.stats.orange > 0)
    if (risky.length > 0) {
      for (const g of risky) expanded.add(`${p.id}:${g.id}`)
    } else {
      // No red/orange risks: expand first 2 groups that actually have items so chart isn't blank
      let count = 0
      for (const g of p.groups) {
        if (g.items.length > 0 && count < 2) {
          expanded.add(`${p.id}:${g.id}`)
          count += 1
        }
      }
    }
  }
  return expanded
}

export interface PersonDailyGroup {
  assignee: string
  assignee_name: string
  overloaded: boolean
  active_3d_count: number
  overdue_count: number
  blocked_count: number
  items: SprintTaskItem[]
}

export function groupItemsByPersonDedup(
  projects: SprintProject[],
  options: { onlyRisk?: boolean; keyword?: string; includeDone?: boolean } = {}
): PersonDailyGroup[] {
  const kw = (options.keyword || '').trim().toLowerCase()
  const dedup = new Map<string, SprintTaskItem>()

  for (const p of projects) {
    for (const g of p.groups) {
      for (const item of g.items) {
        if (item.daily_bucket === 'done') continue
        if (item.done && !options.includeDone) continue
        if (
          options.onlyRisk &&
          item.risk_level !== 'red' &&
          item.risk_level !== 'orange' &&
          item.risk_level !== 'yellow' &&
          !(!item.done && !item.has_schedule)
        ) {
          continue
        }
        if (kw) {
          const hay = `${item.title} ${item.assignee_name} ${item.assignee} ${item.project_name} ${p.group_name} ${item.group_title} ${g.jira_key || ''} ${item.jira_key || ''}`.toLowerCase()
          if (!hay.includes(kw)) continue
        }
        const prev = dedup.get(item.dedup_key)
        const better =
          !prev ||
          RISK_RANK[item.risk_level] < RISK_RANK[prev.risk_level] ||
          (RISK_RANK[item.risk_level] === RISK_RANK[prev.risk_level] &&
            ((item.can_edit && !prev.can_edit) ||
              (item.can_edit === prev.can_edit && item.can_toggle && !prev.can_toggle)))
        if (better) {
          dedup.set(item.dedup_key, item)
        }
      }
    }
  }

  const byPerson = new Map<string, PersonDailyGroup>()
  for (const item of dedup.values()) {
    const key = item.assignee || 'unassigned'
    let group = byPerson.get(key)
    if (!group) {
      group = {
        assignee: item.assignee,
        assignee_name: item.assignee_name || item.assignee || '未分配',
        overloaded: item.assignee_overloaded,
        active_3d_count: item.assignee_load_count,
        overdue_count: 0,
        blocked_count: 0,
        items: []
      }
      byPerson.set(key, group)
    }
    if (item.overdue_days > 0) group.overdue_count += 1
    if (item.block_reason && !item.done) group.blocked_count += 1
    if (item.assignee_overloaded) group.overloaded = true
    if (item.assignee_load_count > group.active_3d_count) {
      group.active_3d_count = item.assignee_load_count
    }
    group.items.push(item)
  }

  for (const group of byPerson.values()) {
    group.items.sort((a, b) => {
      const rDiff = RISK_RANK[a.risk_level] - RISK_RANK[b.risk_level]
      if (rDiff !== 0) return rDiff
      const ea = a.end_date || '9999-12-31'
      const eb = b.end_date || '9999-12-31'
      return ea === eb ? a.raw_id - b.raw_id : ea < eb ? -1 : 1
    })
  }

  return Array.from(byPerson.values()).sort((a, b) => {
    if (a.overloaded !== b.overloaded) return a.overloaded ? -1 : 1
    if (a.overdue_count !== b.overdue_count) return b.overdue_count - a.overdue_count
    if (a.active_3d_count !== b.active_3d_count) return b.active_3d_count - a.active_3d_count
    return b.items.length - a.items.length
  })
}
