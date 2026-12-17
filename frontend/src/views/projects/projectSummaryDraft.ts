import { ref, watch, type Ref } from 'vue'
import type { ProjectSummaryOverview, WritingGenerateResponse } from '@/api/types'
import type PersonalDrafts from '@/components/PersonalDrafts.vue'
import { focusDraftField, type DraftFormLink, type DraftText, type ProgressText } from '@/utils/personalDrafts'

export const TEXT_MAX_LEN = 5000

interface OverviewCellItem {
  key: string
  label: string
  value: number | string
  tone?: 'success' | 'warn' | 'error' | ''
  tip?: string
}

export function projectOverviewCells(ov: ProjectSummaryOverview | null, end: string) {
  const at = ov?.as_of && ov.as_of < end ? '当前' : '期末'
  const periodEndTip = `统计截至 ${ov?.as_of || end}`
  const cells: OverviewCellItem[] = []
  if (!ov || ov.carry !== undefined) {
    cells.push({ key: 'carry', label: '期初结转', value: ov ? (ov.carry ?? '—') : '—' })
  }
  cells.push({ key: 'created', label: '期内新建', value: ov ? ov.created : '—' })
  if (!ov || ov.involved !== undefined) {
    cells.push({ key: 'involved', label: '周期涉及', value: ov ? (ov.involved ?? '—') : '—' })
  }
  cells.push({
    key: 'completed',
    label: '期内完成',
    value: ov ? ov.completed : '—',
    tone: 'success'
  })
  cells.push({
    key: 'open',
    label: at + '未完',
    value: ov ? ov.open : '—',
    tip: periodEndTip
  })
  cells.push({
    key: 'blocked',
    label: at + '阻塞',
    value: ov ? ov.blocked : '—',
    tone: (ov?.blocked ?? 0) > 0 ? 'warn' : '',
    tip: periodEndTip
  })
  cells.push({
    key: 'overdue',
    label: at + '逾期',
    value: ov ? ov.overdue : '—',
    tone: (ov?.overdue ?? 0) > 0 ? 'error' : '',
    tip: periodEndTip
  })
  if (!ov || ov.fixes !== undefined) {
    cells.push({ key: 'fixes', label: '事件整改', value: ov ? (ov.fixes ?? '—') : '—' })
  }
  if (!ov || ov.future !== undefined) {
    cells.push({ key: 'future', label: '未来排期', value: ov ? (ov.future ?? '—') : '—' })
  }
  cells.push({ key: 'events', label: '关联事件', value: ov ? ov.events : '—' })
  if ((ov?.reopened ?? 0) > 0) {
    cells.push({ key: 'reopened', label: '重开', value: ov!.reopened!, tone: 'warn' })
  }
  if ((ov?.unverified ?? 0) > 0) {
    cells.push({ key: 'unverified', label: '时间待核', value: ov!.unverified!, tone: 'warn' })
  }
  return cells
}

type SummaryText = { progress: string; risk: string; plans: string; error: string }

function stripSingleProjectHeader(raw: string): string {
  const lines = raw.split('\n')
  const headers = lines.filter((line) => /^【[^【】]+】$/.test(line.trim()))
  if (headers.length === 1 && /^【[^【】]+】$/.test(lines[0]?.trim() || '')) {
    return lines.slice(1).join('\n').trim()
  }
  return raw
}

export function projectPreviewText(doc: WritingGenerateResponse) {
  const sections = new Map(doc.sections.map((s) => [s.key, s.text.trim()]))
  const text = (key: string) => {
    const value = sections.get(key)
    if (!value || ['—', '暂无可核实记录。', '暂无可核实记录'].includes(value)) return ''
    return stripSingleProjectHeader(value)
  }
  return {
    progress: [text('overview'), text('results')].filter(Boolean).join('\n\n'),
    risk: text('risks'),
    plans: text('plans')
  }
}

export function summaryTextIssue(text: Pick<SummaryText, 'progress' | 'risk' | 'plans'>) {
  const fields = [['进展', text.progress], ['风险与需协调', text.risk], ['后续计划', text.plans]]
  if (!fields.some(([, value]) => value.trim())) return '请先填写进展、风险或后续计划'
  const labels = fields.filter(([, value]) => value.length > TEXT_MAX_LEN).map(([label]) => label)
  return labels.length ? `${labels.join('、')}超过 ${TEXT_MAX_LEN} 字，请先精简` : ''
}

export function fillProjectDraft(
  form: SummaryText,
  doc: WritingGenerateResponse,
  toast: (message: string, tone: 'success' | 'info') => void
) {
  const text = projectPreviewText(doc)
  const filled = (['progress', 'risk', 'plans'] as const).filter((key) => text[key])
  const issue = summaryTextIssue(text)
  if (issue) {
    toast(filled.length ? `${issue}。原表单已保留。` : '预览草稿暂无可核实记录，未覆盖表单内容', 'info')
    return
  }
  if (filled.some((key) => form[key].trim()) && !window.confirm('当前表单已有内容，是否用预览草稿覆盖对应栏目？')) return
  for (const key of filled) form[key] = text[key]
  form.error = ''
  toast('已填入当前总结表单，请核对后点击保存', 'success')
  return true
}

type SummaryForm = SummaryText & { start_date: string; end_date: string; project_id?: number }

export function useSummaryDraftActions(
  form: SummaryForm,
  projectId: Readonly<Ref<number>>,
  drawerOpen: Ref<boolean>,
  openCreate: () => void,
  captureSnapshot: () => void,
  focusId: string,
  toast: Parameters<typeof fillProjectDraft>[2]
) {
  const personal = ref<InstanceType<typeof PersonalDrafts> | null>(null)
  watch(projectId, () => personal.value?.clearFormLink(), { flush: 'sync' })

  function formText(): ProgressText {
    const { start_date, end_date, progress, risk, plans } = form
    const period = [start_date, end_date].filter(Boolean).join(' 至 ')
    return {
      scene: 'progress', project_id: projectId.value, title: (period ? period + ' ' : '') + '项目总结',
      start_date, end_date, progress, risk, plans
    }
  }

  async function savePrivateForm() {
    const text = formText()
    if (await personal.value?.saveForm(text) && JSON.stringify(text) === JSON.stringify(formText())) {
      captureSnapshot()
    }
  }

  function bringSummary(text: DraftText, link?: DraftFormLink) {
    if (text.scene !== 'progress') return false
    if (drawerOpen.value && !window.confirm('带入新建会替换当前表单中未保存的内容，原项目总结不变。确定继续吗？')) return false
    openCreate()
    if (!drawerOpen.value) return false
    if ('project_id' in form) form.project_id = text.project_id
    const { start_date, end_date, progress, risk, plans } = text
    Object.assign(form, { start_date, end_date, progress, risk, plans, error: '' })
    personal.value?.linkToForm(link)
    captureSnapshot()
    focusDraftField(focusId)
    toast('已带入新建表单，请核对日期和正文后手动保存。', 'success')
    return true
  }

  function applyAiProgressDraft(doc: WritingGenerateResponse, done: () => void) {
    if (!drawerOpen.value || !fillProjectDraft(form, doc, toast)) return
    done()
    focusDraftField(focusId)
  }
  return { personal, savePrivateForm, bringSummary, applyAiProgressDraft }
}
