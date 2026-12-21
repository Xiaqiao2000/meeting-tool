import type { WritingGenerateResponse } from '@/api/types'

// Diagnostics belong in the preview, separate from statistical notes in exported reports.
export function writingWarnings(doc: WritingGenerateResponse | null) {
  const warnings = doc?.warnings ?? []
  const failure = doc?.generation?.failure_detail
  return failure ? [...warnings, failure] : warnings
}

// The server signs the last operation. A rewrite only covers its target section.
export function writingOrigin(doc: WritingGenerateResponse) {
  const usage = doc.generation
  const section = usage?.section
  const name = section && doc.sections.find((s) => s.key === section)?.label
  const subject = name ? `「${name}」` : section ? '本段' : ''
  if (doc.mode !== 'llm' || usage?.accepted === 0) {
    const reason = usage?.failure_detail ? '本次未采用 AI 结果，已按记录保留原内容' : doc.warnings?.[doc.warnings.length - 1]
    return {
      kind: 'local',
      label: section ? '保留原文' : '按记录整理',
      detail: section ? `${subject}保留原内容` : reason || '按站内记录直接整理'
    }
  }
  if (!usage) return { kind: 'llm', label: 'AI 生成', detail: 'AI 辅助生成的内容' }
  const sampled = doc.layout === 'projects' && usage.limited && usage.accepted === usage.submitted
  const partial = usage.limited || usage.accepted < usage.submitted
  const count = usage.accepted < usage.submitted
    ? `已生成 ${usage.accepted} / ${usage.submitted} 段，其余按记录保留`
    : `已生成 ${usage.accepted} 段`
  return {
    kind: partial ? 'partial' : 'llm',
    label: section ? 'AI 已改写' : 'AI 生成',
    detail: `${subject}${count}${sampled ? '（已按重点记录归纳）' : '，核对后可直接采用'}`
  }
}
