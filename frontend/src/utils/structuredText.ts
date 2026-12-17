import type {
  WritingGenerateResponse,
  WritingOutlineGroup,
  WritingOutlineItem,
  WritingSection
} from '@/api/types'

export type StructuredBlock =
  | { type: 'project'; title: string }
  | { type: 'stage'; title: string }
  | { type: 'items'; lines: string[] }
  | { type: 'ordered'; lines: string[] }
  | { type: 'code'; lang: string; content: string }
  | { type: 'paragraph'; lines: string[] }
  | { type: 'spacer' }

const PROJECT_LINE_RE = /^【([^【】]+)】$/
const STAGE_LINE_RE = /^「([^「」]+)」$/
const BULLET_LINE_RE = /^[-•]\s+(.*)$/
const ORDERED_LINE_RE = /^\d+[.、)]\s+(.*)$/
const CODE_FENCE_RE = /^```([a-zA-Z0-9_+-]*)\s*$/

/**
 * Safely parse plain-text writing content into display blocks without HTML.
 * Recognizes the agreed hierarchy:
 *   - standalone `【项目名称】` -> project header
 *   - standalone `「里程碑或事件名称」` -> stage subheader
 *   - `- ...` -> unordered item list
 *   - `1. ...` / `1、 ...` -> ordered list
 *   - fenced ```...``` -> plain-text code block
 *   - blank lines -> visual separation between project groups
 */
export function parseStructuredText(raw: string | null | undefined): StructuredBlock[] {
  const normalized = (raw || '').replace(/\r\n/g, '\n').trim()
  if (!normalized) return []

  const rawLines = normalized.split('\n')
  const blocks: StructuredBlock[] = []
  let items: string[] = []
  let ordered: string[] = []
  let paragraph: string[] = []
  let inCode = false
  let codeLang = ''
  let codeLines: string[] = []

  const flushItems = () => {
    if (items.length) {
      blocks.push({ type: 'items', lines: items })
      items = []
    }
  }
  const flushOrdered = () => {
    if (ordered.length) {
      blocks.push({ type: 'ordered', lines: ordered })
      ordered = []
    }
  }
  const flushParagraph = () => {
    if (paragraph.length) {
      blocks.push({ type: 'paragraph', lines: paragraph })
      paragraph = []
    }
  }
  const flushCode = () => {
    if (inCode) {
      blocks.push({ type: 'code', lang: codeLang, content: codeLines.join('\n') })
      inCode = false
      codeLang = ''
      codeLines = []
    }
  }
  const flushAll = () => {
    flushItems()
    flushOrdered()
    flushParagraph()
  }

  for (const rawLine of rawLines) {
    const trimmed = rawLine.trim()
    const fenceMatch = CODE_FENCE_RE.exec(trimmed)
    if (fenceMatch) {
      if (inCode) {
        flushCode()
      } else {
        flushAll()
        inCode = true
        codeLang = fenceMatch[1] || ''
        codeLines = []
      }
      continue
    }
    if (inCode) {
      codeLines.push(rawLine)
      continue
    }

    if (!trimmed) {
      flushAll()
      if (blocks.length && blocks[blocks.length - 1]!.type !== 'spacer') {
        blocks.push({ type: 'spacer' })
      }
      continue
    }

    const projMatch = PROJECT_LINE_RE.exec(trimmed)
    if (projMatch && projMatch[1]) {
      flushAll()
      blocks.push({ type: 'project', title: projMatch[1].trim() })
      continue
    }

    const stageMatch = STAGE_LINE_RE.exec(trimmed)
    if (stageMatch && stageMatch[1]) {
      flushAll()
      blocks.push({ type: 'stage', title: stageMatch[1].trim() })
      continue
    }

    const bulletMatch = BULLET_LINE_RE.exec(trimmed)
    if (bulletMatch) {
      flushOrdered()
      flushParagraph()
      items.push(bulletMatch[1].trim())
      continue
    }

    const orderedMatch = ORDERED_LINE_RE.exec(trimmed)
    if (orderedMatch) {
      flushItems()
      flushParagraph()
      ordered.push(orderedMatch[1].trim())
      continue
    }

    flushItems()
    flushOrdered()
    paragraph.push(rawLine)
  }

  flushCode()
  flushAll()
  while (blocks.length && blocks[blocks.length - 1]!.type === 'spacer') {
    blocks.pop()
  }
  return blocks
}

/**
 * Format structured plain text into clean Markdown preserving project/stage/item hierarchy.
 * Original text stored in document.sections[].text is never mutated (protects HMAC digest).
 */
export function formatStructuredTextForMarkdown(raw: string | null | undefined): string {
  const normalized = (raw || '').replace(/\r\n/g, '\n').trim()
  if (!normalized) return '—'
  const lines = normalized.split('\n')
  const out: string[] = []
  let inCode = false
  for (const line of lines) {
    const trimmed = line.trim()
    if (CODE_FENCE_RE.test(trimmed)) {
      inCode = !inCode
      out.push(trimmed)
      continue
    }
    if (inCode) {
      out.push(line)
      continue
    }
    if (!trimmed) {
      if (out.length && out[out.length - 1] !== '') out.push('')
      continue
    }
    const projMatch = PROJECT_LINE_RE.exec(trimmed)
    if (projMatch && projMatch[1]) {
      if (out.length && out[out.length - 1] !== '') out.push('')
      out.push(`### ${projMatch[1].trim()}`)
      continue
    }
    const stageMatch = STAGE_LINE_RE.exec(trimmed)
    if (stageMatch && stageMatch[1]) {
      out.push(`#### ${stageMatch[1].trim()}`)
      continue
    }
    const cleanLine = line.replace(/^(本人(?:贡献|安排))[\u3000:：]\s*/, '**$1：**')
    out.push(cleanLine)
  }
  return out.join('\n').trim() || '—'
}

export function countOutlineGroupItems(group: WritingOutlineGroup): number {
  let count = 0
  for (const st of group.stages || []) {
    count += Array.isArray(st.items) ? st.items.length : 0
  }
  return count
}

export function formatOutlineItemLine(item: WritingOutlineItem): string {
  const parts: string[] = [item.title]
  const meta: string[] = []
  if (item.owner) meta.push(item.owner)
  if (item.due_date) meta.push(item.due_date)
  if (item.status) meta.push(item.status)
  if (Array.isArray(item.flags) && item.flags.length) {
    meta.push(item.flags.filter(Boolean).join('、'))
  }
  if (meta.length) {
    parts.push(` · ${meta.join(' · ')}`)
  }
  if (item.detail) {
    parts.push(`\n  ${item.detail.replace(/\r?\n/g, '\n  ')}`)
  }
  return `- ${parts.join('')}`
}

export function isBriefDuplicateOfSection(brief: string, sectionText: string): boolean {
  const b = brief.replace(/\s+/g, ' ').trim()
  const s = sectionText.replace(/\s+/g, ' ').trim()
  if (!b || !s) return false
  return s === b
}

export function formatDateRangeLabel(startDate?: string | null, endDate?: string | null, asOf?: string | null): string {
  const s = (startDate || '').trim()
  const e = (endDate || '').trim()
  const a = (asOf || '').trim()
  if (s && e) {
    const span = s === e ? s : `${s} ~ ${e}`
    return a && a !== e ? `${span}（截至 ${a}）` : span
  }
  if (s) return `${s} 起`
  if (e) return `至 ${e}`
  return a ? `截至 ${a}` : ''
}

// Hide empty template slots in the reader only. Editors and exports keep the full document.
export function writingBodySections(sections: WritingSection[]) {
  return sections.filter(({ text }) => text.trim() && !/^暂无可核实记录。?$/.test(text.trim()))
}

export function buildWritingBodyText(doc: Pick<WritingGenerateResponse, 'title' | 'sections'>): string {
  const paragraphs = writingBodySections(doc.sections).map(({ label, text }) => `${label}\n${text.trim()}`)
  return paragraphs.length ? [doc.title, ...paragraphs].filter(Boolean).join('\n\n') : ''
}

/**
 * Build complete plain-text / Markdown output for a reading or writing response,
 * including ALL outline groups (even collapsed ones) and never exposing `digest`.
 */
export function buildSummaryMarkdown(current: WritingGenerateResponse): string {
  const lines: string[] = []
  if (current.title) lines.push(`# ${current.title}`, '')
  const rangeLabel = formatDateRangeLabel(current.start_date, current.end_date, current.as_of)
  if (rangeLabel) {
    lines.push(`> 统计范围：${rangeLabel}`, '')
  }

  const brief = typeof current.brief === 'string' ? current.brief.trim() : ''
  const outline = Array.isArray(current.outline) ? current.outline.filter(Boolean) : []
  if (current.analysis?.length) {
    for (const section of current.analysis) {
      lines.push(`## ${section.label}`, section.text, '')
    }
  }
  if (outline.length > 0) {
    if (brief) {
      lines.push(brief, '')
    }
    for (const group of outline) {
      const urgentMark = group.urgent ? ' [重点关注]' : ''
      lines.push(`## ${group.title}${urgentMark}`)
      for (const stage of group.stages || []) {
        if (stage.title) {
          lines.push(`### ${stage.title}`)
        }
        for (const item of stage.items || []) {
          lines.push(formatOutlineItemLine(item))
        }
      }
      lines.push('')
    }
  } else {
    const sections = current.sections || []
    if (brief) {
      lines.push(brief, '')
    }
    for (const sec of sections) {
      if (brief && sec.key === 'overview' && isBriefDuplicateOfSection(brief, sec.text || '')) {
        continue
      }
      lines.push(`## ${sec.label}`, formatStructuredTextForMarkdown(sec.text), '')
    }
  }

  if (current.suggestions?.length) {
    lines.push('## 建议与下一步')
    for (const item of current.suggestions) {
      lines.push(`- ${item}`)
    }
    lines.push('')
  }

  return lines.join('\n').trim()
}
