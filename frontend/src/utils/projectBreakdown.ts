import type { QuarterlyProjectRow } from '@/api/types'

export function appendProjectBreakdown(lines: string[], projects?: QuarterlyProjectRow[]) {
  if (!projects?.length) return
  const hasReopened = projects.some((row) => (row.reopened ?? 0) > 0)
  const hasUnverified = projects.some((row) => (row.unverified ?? 0) > 0)
  const headers = ['项目', '结转', '新增', '涉及', '完成', '未完', '逾期', '阻塞', '整改', '排期']
  if (hasReopened) headers.push('重开')
  if (hasUnverified) headers.push('时间待核')
  const align = ['---', ...headers.slice(1).map(() => '---:')]
  const rows = projects.map((row) => {
    const name = row.name.replace(/\|/g, '\\|').replace(/[\r\n]+/g, ' ')
    const cells: (string | number)[] = [
      name, row.carry, row.created, row.involved, row.completed, row.open, row.late,
      row.blocked, row.fixes, row.future
    ]
    if (hasReopened) cells.push(row.reopened ?? 0)
    if (hasUnverified) cells.push(row.unverified ?? 0)
    return cells
  })
  lines.push([
    '## 分项目待办明细', '',
    '| ' + headers.join(' | ') + ' |',
    '| ' + align.join(' | ') + ' |',
    ...rows.map((cells) => '| ' + cells.join(' | ') + ' |')
  ].join('\n'))
}
