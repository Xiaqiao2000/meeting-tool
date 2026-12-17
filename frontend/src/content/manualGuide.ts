import markdown from './使用手册.md?raw'
import { manualDemos } from './manualDemos'

// The assistant reads this same file. Keep the small, fixed guide format as text, never HTML.
const [header, ...blocks] = markdown.trim().split(/^## /m)
export const manualTitle = header.replace(/^# /, '').trim()
export const normalize = (value: string) => value.toLowerCase().replace(/\s+/g, '')

// Render only the inline emphasis used in the guide. All content stays plain text.
export function answerParts(line: string) {
  return line.replace(/^- /, '').split(/(「[^」]+」|\*\*[^*]+\*\*|`[^`]+`)/)
    .map((text, i) => i % 2 ? text.replace(/^(\*\*|`)(.+)\1$/, '$2') : text)
}

export const chapters = blocks.map((block, index) => {
  const [main, ...more] = block.trim().split(/^### /m)
  const [title, intro, ...lines] = main.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  const steps = lines.flatMap(line => {
    const fields = line.match(/^\d+\. \*\*(.+?)\*\*\s+(.+)$/)
    return fields ? [{ title: fields[1], text: fields[2] }] : []
  })
  const note = main.match(/^> \*\*(.+?)\*\*\s+(.+)$/m)
  const details = more.map(part => {
    const [question, ...answers] = part.trim().split(/\r?\n/).filter(Boolean)
    return { question, answers }
  })
  const demo = manualDemos[title]
  return {
    title, intro, steps, details, demo, index,
    note: note && { label: note[1], text: note[2] },
    overview: normalize(main),
    searchable: normalize(block + ' ' + (demo?.path ?? ''))
  }
})

export type ManualChapter = typeof chapters[number]
export const chapterGroups = [...new Set(chapters.map(ch => ch.demo?.group ?? '其他'))]

export function searchChapters(search: string) {
  const keyword = normalize(search)
  if (!keyword) return chapters
  function relevance(ch: ManualChapter) {
    if (normalize(ch.title).includes(keyword)) return 3
    if (ch.steps.some(step => normalize(step.title).includes(keyword))) return 2
    return ch.overview.includes(keyword) ? 1 : 0
  }
  return chapters.filter(ch => ch.searchable.includes(keyword)).sort((a, b) => relevance(b) - relevance(a))
}
