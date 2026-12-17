import { nextTick } from 'vue'
import type { Router } from 'vue-router'
import { apiRequest } from '@/api/client'
import type { Project, ProjectNote, ProjectNoteCategory, WritingGenerateResponse } from '@/api/types'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'

export type DraftScene = 'knowledge' | 'progress'
export type DraftVersion = { id: number; version: number }
export type DraftMeta = DraftVersion & {
  scene: DraftScene
  project_id: number | null
  title: string
  updated_at: string
  start_date: string
  end_date: string
}
export type KnowledgeText = {
  scene: 'knowledge'
  project_id: number | null
  title: string
  content: string
  category?: ProjectNoteCategory
  tags?: string[]
  event_ids?: number[]
  remediation_ids?: number[]
  jira_keys?: string[]
}
export type ProgressText = {
  scene: 'progress'
  project_id: number
  title: string
  start_date: string
  end_date: string
  progress: string
  risk: string
  plans: string
}
export type DraftText = KnowledgeText | ProgressText
export type DraftDetail = DraftText & DraftVersion & { updated_at: string }
export type DraftFormLink = DraftVersion & { scene: DraftScene; project_id: number; title: string }
export type DraftDestination = (draft: DraftText, link?: DraftFormLink) => boolean | Promise<boolean>

export function formLinkFor(item: DraftDetail): DraftFormLink | undefined {
  const { id, version, project_id, scene, title } = item
  return project_id ? { id, version, project_id, scene, title } : undefined
}

const base = '/writing/my-drafts'
export const personalDraftsApi = {
  list: (scene: DraftScene, projectId?: number) =>
    apiRequest<DraftMeta[]>(base, { query: { scene, project_id: projectId } }),
  get: (id: number) => apiRequest<DraftDetail>(base + '/' + id),
  save: (text: DraftText, target: DraftVersion | { request_id: string }) =>
    apiRequest<DraftDetail>('id' in target ? base + '/' + target.id : base, {
      method: 'POST',
      body: { ...draftText(text), ...('id' in target ? { version: target.version } : target) }
    }),
  remove: ({ id, version }: DraftVersion) =>
    apiRequest<{ deleted: true }>(base + '/' + id, { method: 'POST', body: { action: 'delete', version } })
}

// Never serialize the AI response, the original record, or attachment metadata into a private draft.
export function draftText(source: DraftText): DraftText {
  const { title, project_id } = source
  if (source.scene === 'knowledge') {
    return { scene: 'knowledge', project_id, title, content: source.content }
  }
  const { start_date, end_date, progress, risk, plans } = source
  return { scene: 'progress', project_id: source.project_id, title, start_date, end_date, progress, risk, plans }
}

function withSopSuffix(raw: string): string {
  const base = raw.trim()
  if (!base) return '处理步骤（SOP）'
  if (/(?:SOP|处理步骤)[）)]?$/i.test(base)) return base.slice(0, NOTE_TITLE_LIMIT)
  const suffix = '（SOP）'
  return base.slice(0, NOTE_TITLE_LIMIT - suffix.length) + suffix
}

export function knowledgePreviewText(
  doc: WritingGenerateResponse,
  projectId: number | null,
  source?: ProjectNote | ProjectNote[] | null
): KnowledgeText {
  const sections = doc.sections
    .filter(s => !['', '—', '暂无可核实记录。', '暂无可核实记录'].includes(s.text.trim()))
    .map(s => '## ' + s.label + '\n' + s.text.trim())
  const base: KnowledgeText = {
    scene: 'knowledge',
    project_id: projectId,
    title: source ? withSopSuffix(doc.title) : doc.title.trim(),
    content: sections.join('\n\n')
  }
  const list = Array.isArray(source) ? source : source ? [source] : []
  if (list.length > 0) {
    base.category = list[0].category
    const tags = Array.from(new Set(list.flatMap(n => n.tags || []))).slice(0, 10)
    if (tags.length) base.tags = tags
    const sameProject = projectId ? list.filter(n => n.project_id === projectId) : list
    const eventIds = Array.from(new Set(sameProject.flatMap(n => n.event_ids || []))).slice(0, 20)
    const remIds = Array.from(new Set(sameProject.flatMap(n => n.remediation_ids || []))).slice(0, 20)
    const jiraKeys = Array.from(new Set(sameProject.flatMap(n => n.jira_keys || []))).slice(0, 20)
    if (eventIds.length) base.event_ids = eventIds
    if (remIds.length) base.remediation_ids = remIds
    if (jiraKeys.length) base.jira_keys = jiraKeys
  }
  return base
}

export const NOTE_TITLE_LIMIT = 80
export const NOTE_CONTENT_LIMIT = 10000

export function noteTextIssue(text: KnowledgeText) {
  if (!text.content.trim()) return '暂无可用正文，请先补充经验内容。'
  if (text.title.length > NOTE_TITLE_LIMIT) return '标题超过 80 字，请精简后再填入，原稿已保留。'
  if (text.content.length > NOTE_CONTENT_LIMIT) return '正文超过 10,000 字，请精简后再填入，原稿已保留。'
  return ''
}

export function canPublishNote(project: Project, store: ReturnType<typeof useAppStore>) {
  return !!store.state.user?.active && !store.isPending.value && !project.deleted &&
    (store.isManager.value || store.involvesProject(project))
}

export function draftRequestId() {
  return globalThis.crypto?.randomUUID?.() ?? Date.now().toString(36) + '-' + Math.random().toString(36).slice(2)
}

export function focusDraftField(id: string) {
  void nextTick(() => {
    // The browser restores focus to the opener when closing a native draft dialog.
    // Wait for it to close, then place the caret in the destination drawer.
    window.requestAnimationFrame(() => {
      const field = document.getElementById(id)
      if (!field?.getClientRects().length) return
      field.focus({ preventScroll: true })
      field.scrollIntoView({ block: 'center' })
    })
  })
}

// A one-use in-memory transfer. Browser history contains only a correlation ID, never draft text.
let pending: { key: string; owner: string; text: KnowledgeText; link?: DraftFormLink; timer: number } | null = null
function dropTransfer(key: string) {
  if (pending?.key !== key) return
  window.clearTimeout(pending.timer)
  pending = null
}

export async function bringToProjectBoard(router: Router, from: string, text: KnowledgeText, link?: DraftFormLink) {
  const owner = useAppStore().state.user?.id
  if (!owner || !text.project_id) return false
  if (pending) dropTransfer(pending.key)
  const key = draftRequestId()
  pending = { key, owner, text: { ...text }, link, timer: window.setTimeout(() => dropTransfer(key), 60000) }
  const location = buildProjectDetailLocation(text.project_id, { from, tab: 'board' })
  let moved = false
  try {
    const failure = await router.push({ ...location, state: { noteDraftTransfer: key } })
    moved = !failure && window.history.state?.noteDraftTransfer === key
    return moved
  } finally {
    if (!moved) dropTransfer(key)
  }
}

export function takeBoardTransfer(projectId: number) {
  const transfer = pending
  if (!transfer || transfer.key !== window.history.state?.noteDraftTransfer) return null
  dropTransfer(transfer.key)
  return transfer.owner === useAppStore().state.user?.id && transfer.text.project_id === projectId
    ? { text: transfer.text, link: transfer.link }
    : null
}
