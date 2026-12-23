import type { MeetingAgenda } from '@/api/types'

export function clampMinutes(value: number): number {
  const rounded = Math.round((Number(value) || 5) / 5) * 5
  return Math.max(5, Math.min(60, rounded))
}

export function buildMeetingAgenda(items: MeetingAgenda['items'], excluded: number[]): MeetingAgenda {
  const included = new Set(items.map((item) => item.project_id))
  return { items, excluded_ids: [...new Set(excluded)].filter((id) => !included.has(id)) }
}
