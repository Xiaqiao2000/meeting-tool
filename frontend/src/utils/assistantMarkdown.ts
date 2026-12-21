/**
 * Zero-dependency, XSS-safe Markdown block & inline parser for the Tool Assistant.
 * Supports headings, paragraphs, GFM tables, blockquotes, fenced code blocks with language,
 * nested lists (ul/ol), horizontal rules, bold, italic, inline code, and safe relative links.
 * Never outputs raw HTML.
 */

export type InlineSegment =
  | { type: 'text'; text: string }
  | { type: 'strong'; text: string }
  | { type: 'em'; text: string }
  | { type: 'code'; text: string }
  | { type: 'link'; text: string; route: string }

export interface ListItemNode {
  lines: InlineSegment[][]
  children?: InlineSegment[][]
  ordinal?: number
}

export type AnswerBlock =
  | { type: 'heading'; level: number; segments: InlineSegment[] }
  | { type: 'code'; lang: string; text: string }
  | { type: 'blockquote'; lines: InlineSegment[][] }
  | { type: 'table'; headers: InlineSegment[][]; rows: InlineSegment[][][] }
  | { type: 'ul'; items: ListItemNode[] }
  | { type: 'ol'; items: ListItemNode[] }
  | { type: 'hr' }
  | { type: 'paragraph'; lines: InlineSegment[][]; statistics?: boolean }

const SAFE_ROUTE_RE = /^\/(?!\/)[^\s\\<>]*$/

export function parseInlineSegments(line: string): InlineSegment[] {
  const segments: InlineSegment[] = []
  const tokenRegex = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`|\*[^*\n]+?\*|\[[^\]\n]+\]\(\/[^)\s\n]+\))/g
  let lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = tokenRegex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ type: 'text', text: line.slice(lastIndex, match.index) })
    }
    const token = match[0]
    if (token.startsWith('**') && token.endsWith('**') && token.length > 4) {
      segments.push({ type: 'strong', text: token.slice(2, -2) })
    } else if (token.startsWith('`') && token.endsWith('`') && token.length > 2) {
      segments.push({ type: 'code', text: token.slice(1, -1) })
    } else if (token.startsWith('*') && token.endsWith('*') && token.length > 2) {
      segments.push({ type: 'em', text: token.slice(1, -1) })
    } else if (token.startsWith('[')) {
      const m = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token)
      if (m && m[1] && m[2] && SAFE_ROUTE_RE.test(m[2])) {
        segments.push({ type: 'link', text: m[1], route: m[2] })
      } else {
        segments.push({ type: 'text', text: token })
      }
    } else {
      segments.push({ type: 'text', text: token })
    }
    lastIndex = tokenRegex.lastIndex
  }

  if (lastIndex < line.length) {
    segments.push({ type: 'text', text: line.slice(lastIndex) })
  }
  if (segments.length === 0) {
    segments.push({ type: 'text', text: line })
  }
  return segments
}

// Reflow only the rendered prose. Signed history and copy actions use the original answer.
function parseProseLines(raw: string, statistics = false): InlineSegment[][] {
  const segments = parseInlineSegments(raw)
  // Roughly two lines in the regular drawer. Keep brief replies together.
  const dense = statistics || segments.reduce((sum, part) => sum + part.text.length, 0) >= 60
  const lines: InlineSegment[][] = []
  let line: InlineSegment[] = []
  const flush = () => {
    if (line.length) lines.push(line)
    line = []
  }
  for (const [i, part] of segments.entries()) {
    if (part.type === 'strong' && /[。；！？　]\s*$/.test(line[line.length - 1]?.text ?? '') &&
        (/[：:]$/.test(part.text) || /^[：:　]/.test(segments[i + 1]?.text ?? ''))) {
      flush()
    }
    if (!dense || part.type !== 'text') {
      line.push(part)
      continue
    }
    let start = 0
    for (const match of part.text.matchAll(/[。；](?![”’」』）】])\s*/g)) {
      line.push({ type: 'text', text: part.text.slice(start, match.index + 1) })
      flush()
      start = match.index + match[0].length
    }
    if (start < part.text.length) line.push({ type: 'text', text: part.text.slice(start) })
  }
  flush()
  return lines
}

function splitTableRow(line: string): string[] {
  const stripped = line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '')
  const cells: string[] = []
  let cell = ''
  // Keep escaped pipes and code such as `a | b` in one cell. Only a literal line break
  // marker in a table is translated to text. All rendering still uses Vue text nodes.
  for (const token of stripped.match(/\\\||`[^`]*`|\||[^\\`|]+|./g) || []) {
    if (token === '|') {
      cells.push(cell.trim())
      cell = ''
    } else {
      cell += token === '\\|' ? '|' : token.startsWith('`') ? token : token.replace(/<br\s*\/?>/gi, '\n')
    }
  }
  cells.push(cell.trim())
  return cells
}

function isTableSeparator(line: string): boolean {
  const cells = splitTableRow(line)
  return cells.length >= 2 && cells.every((c) => /^:?-{2,}:?$/.test(c))
}

function looksLikeTableRow(line: string): boolean {
  const t = line.trim()
  return t.includes('|') && splitTableRow(t).length >= 2
}

export function parseAnswerBlocks(raw: string): AnswerBlock[] {
  const normalized = (raw || '').replace(/\r\n/g, '\n').trim()
  if (!normalized) return []

  const lines = normalized.split('\n')
  const blocks: AnswerBlock[] = []
  let paragraphLines: InlineSegment[][] = []
  let statistics = false
  let quoteLines: InlineSegment[][] = []
  let ulItems: ListItemNode[] = []
  let olItems: ListItemNode[] = []

  const flushParagraph = () => {
    if (paragraphLines.length > 0) {
      blocks.push({ type: 'paragraph', lines: paragraphLines, statistics })
      paragraphLines = []
      statistics = false
    }
  }
  const flushQuote = () => {
    if (quoteLines.length > 0) {
      blocks.push({ type: 'blockquote', lines: quoteLines })
      quoteLines = []
    }
  }
  const flushUl = () => {
    if (ulItems.length > 0) {
      blocks.push({ type: 'ul', items: ulItems })
      ulItems = []
    }
  }
  const flushOl = () => {
    if (olItems.length > 0) {
      blocks.push({ type: 'ol', items: olItems })
      olItems = []
    }
  }
  const flushAll = () => {
    flushParagraph()
    flushQuote()
    flushUl()
    flushOl()
  }

  let code: { lang: string; lines: string[] } | null = null

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i] ?? ''
    const trimmed = line.trim()

    if (trimmed.startsWith('```')) {
      flushAll()
      if (code) {
        blocks.push({ type: 'code', lang: code.lang, text: code.lines.join('\n') })
        code = null
      } else {
        const lang = trimmed.slice(3).trim().replace(/[^a-zA-Z0-9_+#.-]/g, '').slice(0, 20)
        code = { lang, lines: [] }
      }
      continue
    }
    if (code) {
      code.lines.push(line)
      continue
    }
    if (!trimmed) {
      flushAll()
      continue
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushAll()
      blocks.push({ type: 'hr' })
      continue
    }

    // GFM Table: header line + separator line
    const nextLine = lines[i + 1] ?? ''
    if (looksLikeTableRow(trimmed) && isTableSeparator(nextLine)) {
      flushAll()
      const headerCells = splitTableRow(trimmed).map(parseInlineSegments)
      const colCount = headerCells.length
      const rows: InlineSegment[][][] = []
      i += 2
      while (i < lines.length && looksLikeTableRow(lines[i] ?? '') && !(lines[i] ?? '').trim().startsWith('```')) {
        const rawCells = splitTableRow(lines[i] ?? '')
        const normalizedRow: InlineSegment[][] = []
        for (let c = 0; c < colCount; c += 1) {
          normalizedRow.push(parseInlineSegments(rawCells[c] ?? ''))
        }
        rows.push(normalizedRow)
        i += 1
      }
      i -= 1
      blocks.push({ type: 'table', headers: headerCells, rows })
      continue
    }

    // Blockquote
    const quoteMatch = trimmed.match(/^>\s?(.*)$/)
    if (quoteMatch) {
      flushParagraph()
      flushUl()
      flushOl()
      quoteLines.push(parseInlineSegments((quoteMatch[1] ?? '').trim()))
      continue
    }

    // Headings
    const headingMatch = trimmed.match(/^(#{1,6})\s+(.+)$/)
    if (headingMatch && headingMatch[1] && headingMatch[2]) {
      flushAll()
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        segments: parseInlineSegments(headingMatch[2].trim())
      })
      continue
    }

    const stats = trimmed.match(/^\*\*站内统计\*\*(?:\s+|$)/)
    if (stats) {
      flushAll()
      statistics = true
      paragraphLines.push([{ type: 'strong', text: '站内统计' }])
      const rest = trimmed.slice(stats[0].length)
      if (rest) paragraphLines.push(...parseProseLines(rest, true))
      continue
    }

    // In a local agenda, reports and stages are sections of a single meeting topic.
    if (/^【议题】.+$/.test(trimmed)) {
      flushAll()
      blocks.push({ type: 'heading', level: 3, segments: parseInlineSegments(trimmed) })
      continue
    }
    if (/^【[^】]+】(?:「[^」]+」)?$/.test(trimmed) || (/^「[^」]+」$/.test(trimmed) && nextLine.trim())) {
      flushAll()
      paragraphLines.push(parseInlineSegments(trimmed).map(part =>
        part.type === 'text' ? { type: 'strong', text: part.text } : part
      ))
      continue
    }

    // The assistant often marks a section title with a line of bold text, without a #.
    const boldTitle = trimmed.match(/^\*\*([^*]{1,64})\*\*$/)
    if (boldTitle?.[1] && lines.length > 1) {
      flushAll()
      blocks.push({ type: 'heading', level: 2, segments: parseInlineSegments(boldTitle[1]) })
      continue
    }

    // Nested list item (2+ leading spaces before list marker)
    const indentedListMatch = line.match(/^(?:\s{2,}|\t)(?:[-*•·]|\d+[.)、])\s+(.+)$/)
    if (indentedListMatch && indentedListMatch[1]) {
      const targetList = ulItems.length > 0 ? ulItems : olItems.length > 0 ? olItems : null
      if (targetList && targetList.length > 0) {
        const lastItem = targetList[targetList.length - 1]!
        if (!lastItem.children) lastItem.children = []
        lastItem.children.push(parseInlineSegments(indentedListMatch[1].trim()))
        continue
      }
    }

    // Unordered list
    const ulMatch = trimmed.match(/^(?:[-*•·])\s+(.+)$/)
    if (ulMatch && ulMatch[1]) {
      flushParagraph()
      flushQuote()
      flushOl()
      ulItems.push({ lines: parseProseLines(ulMatch[1].trim()) })
      continue
    }

    // Ordered list
    const olMatch = trimmed.match(/^(\d{1,9})[.)、]\s+(.+)$/)
    if (olMatch && olMatch[2]) {
      flushParagraph()
      flushQuote()
      flushUl()
      olItems.push({ ordinal: Number(olMatch[1]), lines: parseProseLines(olMatch[2].trim()) })
      continue
    }

    flushQuote()
    flushUl()
    flushOl()
    paragraphLines.push(...parseProseLines(trimmed, statistics))
  }

  flushAll()
  if (code) {
    blocks.push({ type: 'code', lang: code.lang, text: code.lines.join('\n') })
  }
  return blocks
}
