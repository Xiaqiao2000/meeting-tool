import { clearListReads, readList, type ListRead } from './listReads'
import { csrfCookieName, withAppBase } from '@/utils/basePath'
import type { LoginChallenge } from './loginEncryption'
import type {
  AnalyticsOverviewResponse,
  AuditEntry,
  AuthMode,
  EventRemediationDetail,
  EventRemediationListItem,
  EventRemediationPlanType,
  EventRemediationTask,
  Group,
  IncidentAiTaskDraft,
  IncidentAiTasksResponse,
  IncidentBatchTaskItem,
  IncidentBatchTasksResponse,
  IncidentPlanItem,
  IncidentPlanItemTaskResponse,
  IncidentTimelineEntry,
  JiraCreateOptions,
  JiraStatusRecord,
  JiraSubmitResultItem,
  JiraVerificationRequest,
  JiraVerificationDecision,
  JiraVerificationResult,
  JiraVerifiedIssue,
  KnowledgePageQuery,
  KnowledgePageResponse,
  Meeting,
  MeetingAgenda,
  MeetingConclusionLinkPayload,
  MeetingCreatePayload,
  MeetingKind,
  MeetingPageQuery,
  MeetingPageResponse,
  MeetingPreviewResponse,
  Milestone,
  MinutesEdition,
  MinutesResponse,
  MinutesSection,
  Person,
  PeopleImportResult,
  Project,
  ProjectEvent,
  ProjectEventSource,
  ProjectHandoverResponse,
  ProjectListItem,
  ProjectNote,
  ProjectNoteCategory,
  ProjectNoteHistoryEntry,
  ProjectNoteOptionsResponse,
  ProjectSummary,
  ProjectSummaryOverview,
  ProjectTimelineEntry,
  ProjectStatus,
  QuarterlyEvidenceResponse,
  QuarterlyProjectOption,
  QuarterlyScope,
  QuarterlySummaryResponse,
  QuarterlyWritePayload,
  SprintBoardResponse,
  SprintScope,
  SystemRole,
  SystemStatusResponse,
  Todo,
  TodoImportResult,
  TodoImportScope,
  TodoListQuery,
  TodoPriority,
  TodoStatus,
  WorkbenchOverviewResponse,
  WorkItem,
  WorkItemListQuery,
  WorkItemProjectCount,
  WritingGeneratePayload,
  WritingGenerateResponse,
  WritingReportAction,
  WritingReportDetail,
  SummaryHistoryItem,
  WritingSettingsResponse,
  WritingSettingsSavePayload
} from './types'

export const sessionUnauthorizedEvent = 'ops-session-unauthorized'

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly data?: unknown) {
    super(message)
    this.name = 'ApiError'
  }

  get reference(): string {
    if (!this.data || typeof this.data !== 'object' || !('reference' in this.data)) return ''
    const ref = this.data.reference
    return typeof ref === 'string' && /^[0-9a-f]{32}$/.test(ref) ? ref : ''
  }
}

export function getCookie(name: string): string {
  if (typeof document === 'undefined') return ''
  const parts = document.cookie ? document.cookie.split('; ') : []
  for (const part of parts) {
    const idx = part.indexOf('=')
    if (idx < 0) continue
    // Django sets an ASCII token. Other applications on this host may use
    // literal percent signs in their cookie names or values.
    if (part.slice(0, idx) === name) return part.slice(idx + 1)
  }
  return ''
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE'
  body?: Record<string, unknown> | FormData
  query?: Record<string, string | number | boolean | null | undefined>
  signal?: AbortSignal
  listRead?: ListRead
  revalidate?: object | null
}

// 仅在调用方提供当前快照时复用校验值，页面或账号切换后不按 URL 复用数据。
const entityTags = new WeakMap<object, string>()

function normalizeApiPath(path: string): string {
  // Never append trailing slash per API.md
  const cleanPath = path.startsWith('/api') ? path : `/api${path.startsWith('/') ? '' : '/'}${path}`
  return cleanPath.length > 1 && cleanPath.endsWith('/') ? cleanPath.slice(0, -1) : cleanPath
}

export function buildApiUrl(path: string, query?: RequestOptions['query']): string {
  const apiPath = normalizeApiPath(path)
  const prefixed = withAppBase(apiPath) || apiPath
  if (!query) return prefixed
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== '') {
      sp.set(k, String(v))
    }
  }
  const qs = sp.toString()
  if (!qs) return prefixed
  return `${prefixed}${prefixed.includes('?') ? '&' : '?'}${qs}`
}

const buildUrl = buildApiUrl

function currentCsrfToken(): string {
  return getCookie(csrfCookieName())
}

let csrfFetchPromise: Promise<void> | null = null

async function ensureCsrfToken(): Promise<string> {
  const existing = currentCsrfToken()
  if (existing) return existing
  if (!csrfFetchPromise) {
    csrfFetchPromise = fetch(buildUrl('/api/session'), { credentials: 'same-origin', cache: 'no-store' })
      .catch(() => null)
      .then(() => undefined)
      .finally(() => {
        csrfFetchPromise = null
      })
  }
  await csrfFetchPromise
  return currentCsrfToken()
}

let forbiddenHandler: (() => void) | null = null
let lastForbiddenNotifyAt = 0
const FORBIDDEN_NOTIFY_COOLDOWN_MS = 1500

export function setForbiddenHandler(handler: (() => void) | null) {
  forbiddenHandler = handler
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method || 'GET'
  const apiPath = normalizeApiPath(path)
  const url = buildUrl(apiPath, options.query)
  if (method === 'GET') {
    if (options.listRead && !url.includes('?')) {
      return readList(url, options.listRead, currentCsrfToken(), () => send<T>(apiPath, url, method, options))
    }
    return send<T>(apiPath, url, method, options)
  }
  clearListReads()
  try {
    return await send<T>(apiPath, url, method, options)
  } finally {
    clearListReads()
  }
}

async function send<T>(apiPath: string, url: string, method: string, options: RequestOptions): Promise<T> {
  const headers: Record<string, string> = {
    Accept: 'application/json'
  }
  const form = options.body instanceof FormData ? options.body : undefined
  const tag = options.revalidate && entityTags.get(options.revalidate)
  if (tag) headers['If-None-Match'] = tag

  if (method !== 'GET') {
    const csrf = await ensureCsrfToken()
    if (csrf) {
      headers['X-CSRFToken'] = csrf
    }
    if (!form) headers['Content-Type'] = 'application/json'
  }

  const res = await fetch(url, {
    method,
    headers,
    signal: options.signal,
    credentials: 'same-origin',
    cache: 'no-store',
    body: method !== 'GET' ? form ?? JSON.stringify(options.body ?? {}) : undefined
  })

  if (tag && res.status === 304) return options.revalidate as T
  if (res.status === 204) {
    return undefined as T
  }

  const rawText = await res.text()
  let parsed: any = null
  if (rawText) {
    try {
      parsed = JSON.parse(rawText)
    } catch {
      parsed = null
    }
  }

  if (!res.ok) {
    if (res.status === 401 || res.status === 403) clearListReads()
    if (res.status === 401 && !/^\/api\/(?:login|logout|session)(?:\?|$)/.test(apiPath)) {
      window.dispatchEvent(new Event(sessionUnauthorizedEvent))
    } else if (
      res.status === 403 &&
      forbiddenHandler &&
      !/^\/api\/(?:login|logout|session)(?:\?|$)/.test(apiPath)
    ) {
      const now = Date.now()
      if (now - lastForbiddenNotifyAt >= FORBIDDEN_NOTIFY_COOLDOWN_MS) {
        lastForbiddenNotifyAt = now
        try {
          forbiddenHandler()
        } catch {
          // ignore handler errors
        }
      }
    }
    const errMsg =
      (parsed && typeof parsed.error === 'string' && parsed.error) ||
      `请求失败 (${res.status})`
    throw new ApiError(errMsg, res.status, parsed)
  }

  if (options.revalidate !== undefined && parsed && typeof parsed === 'object') {
    const nextTag = res.headers.get('ETag')
    if (nextTag) entityTags.set(parsed, nextTag)
  }
  return parsed as T
}

export const api = {
  // Session & Auth
  async getSession(initialPath: string) {
    const session = await apiRequest<{
      user: Person | null
      auth_mode?: AuthMode
      feedback_url?: string
      people?: Person[]
      groups?: Group[]
      projects?: ProjectListItem[]
    }>('/api/session', {
      query: {
        catalog: 1,
        view: initialPath === '/projects' || initialPath === '/archives' ? 'projects' : undefined
      }
    })
    if (!session || !(session.user === null || (typeof session.user?.id === 'string' && typeof session.user.role === 'string'))) {
      throw new ApiError('未能读取有效的会话信息，请重试', 502)
    }
    return session
  },
  async login(username: string, password: string, initialPath?: string) {
    const issued = await apiRequest<LoginChallenge>('/api/login/challenge', {
      method: 'POST',
      body: { username }
    })
    let encrypted
    try {
      const { encryptPassword } = await import('./loginEncryption')
      encrypted = encryptPassword(password, issued)
    } catch {
      throw new ApiError('无法加密登录密码，请刷新页面后重试', 0)
    }
    const session = await apiRequest<{
      user: Person
      auth_mode?: AuthMode
      feedback_url?: string
      people?: Person[]
      groups?: Group[]
      projects?: ProjectListItem[]
    }>('/api/login', {
      method: 'POST',
      query: {
        catalog: 1,
        view: initialPath === '/projects' || initialPath === '/archives' ? 'projects' : undefined
      },
      body: { username, ...encrypted }
    })
    return session
  },
  logout() {
    return apiRequest<Record<string, unknown>>('/api/logout', {
      method: 'POST',
      body: {}
    })
  },

  // People & Groups
  listPeople() {
    return apiRequest<Person[]>('/api/people')
  },
  peopleTemplateUrl(): string {
    return buildUrl('/api/people/import/template')
  },
  importPeopleExcel(file: File, request: { mode: 'preview'; signal: AbortSignal } | { mode: 'commit'; previewKey: string }) {
    const body = new FormData()
    body.append('file', file)
    if (request.mode === 'commit') body.append('preview_key', request.previewKey)
    return apiRequest<PeopleImportResult>('/api/people/import/excel', {
      method: 'POST',
      query: { mode: request.mode },
      body,
      signal: request.mode === 'preview' ? request.signal : undefined
    })
  },
  importPeople(
    people: Array<{
      id: string
      name: string
      role?: SystemRole
      active?: boolean
      dept?: string
      email?: string
      mobile?: string
    }>
  ) {
    return apiRequest<Person[] | { count?: number; people?: Person[] }>('/api/people/import', {
      method: 'POST',
      body: { people }
    })
  },
  checkPersonDisable(username: string) {
    return apiRequest<{ pending_remediation: boolean }>(`/api/people/${encodeURIComponent(username)}`)
  },
  updatePerson(
    username: string,
    patch: {
      role?: SystemRole
      active?: boolean
      transfers?: Array<{ id: number; version: number; assignee: string }>
      name?: string
      dept?: string
      email?: string
      mobile?: string
    }
  ) {
    return apiRequest<Person>(`/api/people/${encodeURIComponent(username)}`, {
      method: 'PATCH',
      body: patch
    })
  },
  listGroups() {
    return apiRequest<Group[]>('/api/groups')
  },
  createGroup(payload: { name: string; order?: number; active?: boolean }) {
    return apiRequest<Group>('/api/groups', {
      method: 'POST',
      body: payload
    })
  },
  updateGroup(id: number, patch: { name?: string; order?: number; active?: boolean }) {
    return apiRequest<Group>(`/api/groups/${Number(id)}`, {
      method: 'PATCH',
      body: patch
    })
  },

  // Projects
  listProjects(mode: ListRead = 'fresh', options?: { deleted?: boolean }) {
    if (options?.deleted) {
      return apiRequest<ProjectListItem[]>('/api/projects', {
        query: { deleted: 1 }
      })
    }
    return apiRequest<ProjectListItem[]>('/api/projects', { listRead: mode })
  },
  getProject(id: number) {
    return apiRequest<Project>(`/api/projects/${Number(id)}`)
  },
  projectTimeline(id: number) {
    return apiRequest<ProjectTimelineEntry[]>(`/api/projects/${Number(id)}/timeline`)
  },
  createProject(payload: {
    name: string
    group_id?: number | null
    group_name?: string
    event_system_ids?: string[]
    reporter?: string
    followers: string[]
    status?: ProjectStatus
    start_date?: string | null
    end_date?: string | null
    risk?: string
    sprint_active?: boolean
    sprint_target_date?: string | null
  }) {
    return apiRequest<Project>('/api/projects', {
      method: 'POST',
      body: payload
    })
  },
  updateProject(
    id: number,
    patch: {
      version: number
      name?: string
      group_id?: number | null
      group_name?: string
      event_system_ids?: string[]
      reporter?: string
      followers?: string[]
      status?: ProjectStatus
      start_date?: string | null
      end_date?: string | null
      risk?: string
      sprint_active?: boolean
      sprint_target_date?: string | null
      sprint_scope?: SprintScope | null
    }
  ) {
    return apiRequest<Project>(`/api/projects/${Number(id)}`, {
      method: 'PATCH',
      body: { ...patch, version: Number(patch.version) }
    })
  },
  deleteProject(id: number, version: number) {
    return apiRequest<void>(`/api/projects/${Number(id)}`, {
      method: 'DELETE',
      body: { version: Number(version) }
    })
  },
  restoreProject(id: number, version: number) {
    return apiRequest<Project>(`/api/projects/${Number(id)}/restore`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },

  // Project Summaries (会前项目总结)
  listProjectSummaries(projectId: number) {
    return apiRequest<ProjectSummary[]>(`/api/projects/${Number(projectId)}/summaries`)
  },
  createProjectSummary(
    projectId: number,
    payload: {
      start_date: string
      end_date: string
      progress: string
      risk: string
      plans?: string
    }
  ) {
    return apiRequest<ProjectSummary>(`/api/projects/${Number(projectId)}/summaries`, {
      method: 'POST',
      body: payload
    })
  },
  updateProjectSummary(
    projectId: number,
    pk: number,
    payload: {
      version: number
      start_date: string
      end_date: string
      progress: string
      risk: string
      plans?: string
    }
  ) {
    return apiRequest<ProjectSummary>(
      `/api/projects/${Number(projectId)}/summaries/${Number(pk)}`,
      {
        method: 'PATCH',
        body: { ...payload, version: Number(payload.version) }
      }
    )
  },
  deleteProjectSummary(projectId: number, summaryId: number, version: number) {
    return apiRequest<void>(`/api/projects/${projectId}/summaries/${summaryId}`, {
      method: 'DELETE',
      body: { version }
    })
  },
  getProjectSummaryOverview(projectId: number, startDate: string, endDate: string) {
    return apiRequest<ProjectSummaryOverview>(
      `/api/projects/${Number(projectId)}/summaries/overview`,
      {
        query: {
          start_date: startDate,
          end_date: endDate
        }
      }
    )
  },
  listSummaries(query?: { start_date?: string; end_date?: string }) {
    return apiRequest<ProjectSummary[]>('/api/summaries', {
      query: query
        ? {
            start_date: query.start_date || undefined,
            end_date: query.end_date || undefined
          }
        : undefined
    })
  },

  // Project Notes & Knowledge Base (项目留言板与经验知识库)
  listProjectNotes(
    projectId: number,
    query?: {
      q?: string
      category?: ProjectNoteCategory | ''
      tag?: string
      favorite?: 1 | boolean
      pinned?: 1 | boolean
    }
  ) {
    return apiRequest<ProjectNote[]>(`/api/projects/${Number(projectId)}/notes`, {
      query: query
        ? {
            q: query.q?.trim() || undefined,
            category: query.category || undefined,
            tag: query.tag?.trim() || undefined,
            favorite: query.favorite ? 1 : undefined,
            pinned: query.pinned ? 1 : undefined
          }
        : undefined
    })
  },
  createProjectNote(
    projectId: number,
    payload: {
      title: string
      category?: ProjectNoteCategory
      content: string
      pinned?: boolean
      tags?: string[]
      event_ids?: number[]
      remediation_ids?: number[]
      jira_keys?: string[]
    }
  ) {
    const body: Record<string, unknown> = {
      title: payload.title,
      category: payload.category || 'other',
      content: payload.content
    }
    if (payload.pinned !== undefined) {
      body.pinned = Boolean(payload.pinned)
    }
    if (payload.tags !== undefined) body.tags = payload.tags
    if (payload.event_ids !== undefined) body.event_ids = payload.event_ids.map((n) => Number(n))
    if (payload.remediation_ids !== undefined) {
      body.remediation_ids = payload.remediation_ids.map((n) => Number(n))
    }
    if (payload.jira_keys !== undefined) body.jira_keys = payload.jira_keys
    return apiRequest<ProjectNote>(`/api/projects/${Number(projectId)}/notes`, {
      method: 'POST',
      body
    })
  },
  updateProjectNote(
    projectId: number,
    noteId: number,
    payload: {
      version: number
      title?: string
      category?: ProjectNoteCategory
      content?: string
      pinned?: boolean
      tags?: string[]
      event_ids?: number[]
      remediation_ids?: number[]
      jira_keys?: string[]
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(payload.version)
    }
    if (payload.title !== undefined) body.title = payload.title
    if (payload.category !== undefined) body.category = payload.category
    if (payload.content !== undefined) body.content = payload.content
    if (payload.pinned !== undefined) body.pinned = Boolean(payload.pinned)
    if (payload.tags !== undefined) body.tags = payload.tags
    if (payload.event_ids !== undefined) body.event_ids = payload.event_ids.map((n) => Number(n))
    if (payload.remediation_ids !== undefined) {
      body.remediation_ids = payload.remediation_ids.map((n) => Number(n))
    }
    if (payload.jira_keys !== undefined) body.jira_keys = payload.jira_keys
    return apiRequest<ProjectNote>(
      `/api/projects/${Number(projectId)}/notes/${Number(noteId)}`,
      {
        method: 'PATCH',
        body
      }
    )
  },
  deleteProjectNote(projectId: number, noteId: number, version: number) {
    return apiRequest<void>(
      `/api/projects/${Number(projectId)}/notes/${Number(noteId)}`,
      {
        method: 'DELETE',
        body: { version: Number(version) }
      }
    )
  },
  saveProjectNoteWithAttachments(
    projectId: number,
    note: {
      id?: number
      version?: number
      title: string
      content: string
      category: ProjectNoteCategory
      pinned?: boolean
      tags?: string[]
      event_ids?: number[]
      remediation_ids?: number[]
      jira_keys?: string[]
    },
    files: File[],
    remove: number[]
  ) {
    const body = new FormData()
    body.append('note', JSON.stringify({ ...note, remove }))
    for (const file of files) body.append('file', file)
    return apiRequest<ProjectNote>(`/api/projects/${Number(projectId)}/notes/save`, { method: 'POST', body })
  },
  getProjectNoteOptions(projectId: number) {
    return apiRequest<ProjectNoteOptionsResponse>(
      `/api/projects/${Number(projectId)}/notes/options`
    )
  },
  toggleProjectNoteFavorite(projectId: number, noteId: number, favorite: boolean) {
    return apiRequest<{ favorite: boolean }>(
      `/api/projects/${Number(projectId)}/notes/${Number(noteId)}/favorite`,
      {
        method: 'POST',
        body: { favorite: Boolean(favorite) }
      }
    )
  },
  listProjectNoteHistory(projectId: number, noteId: number) {
    return apiRequest<ProjectNoteHistoryEntry[]>(
      `/api/projects/${Number(projectId)}/notes/${Number(noteId)}/history`
    )
  },
  getProjectHandover(projectId: number) {
    return apiRequest<ProjectHandoverResponse>(
      `/api/projects/${Number(projectId)}/notes/handover`
    )
  },
  listKnowledge(query?: KnowledgePageQuery, signal?: AbortSignal) {
    return apiRequest<KnowledgePageResponse>('/api/knowledge', {
      query: query
        ? {
            q: query.q?.trim() || undefined,
            project_id: query.project_id ? Number(query.project_id) : undefined,
            category: query.category || undefined,
            tag: query.tag?.trim() || undefined,
            favorite: query.favorite ? 1 : undefined,
            pinned: query.pinned ? 1 : undefined,
            page: query.page ? Math.max(1, Math.floor(Number(query.page))) : 1,
            page_size: query.page_size
              ? Math.min(100, Math.max(1, Math.floor(Number(query.page_size))))
              : 20
          }
        : undefined,
      signal
    })
  },
  noteAttachmentUrl(
    projectId: number,
    noteId: number,
    attachmentId: number,
    inline = false
  ): string {
    return buildApiUrl(
      `/api/projects/${Number(projectId)}/notes/${Number(noteId)}/attachments/${Number(attachmentId)}`,
      inline ? { inline: 1 } : undefined
    )
  },

  // Milestones
  listMilestones(projectId?: number, mode: ListRead = 'fresh') {
    return apiRequest<Milestone[]>('/api/milestones', {
      listRead: mode,
      query: projectId ? { project_id: Number(projectId) } : undefined
    })
  },
  createMilestone(payload: {
    project_id: number
    meeting_id?: number
    title: string
    description?: string
    assignee?: string | null
    start_date?: string | null
    end_date?: string | null
    order?: number
  }) {
    return apiRequest<Milestone>('/api/milestones', {
      method: 'POST',
      body: { ...payload, project_id: Number(payload.project_id) }
    })
  },
  updateMilestone(
    id: number,
    patch: {
      version: number
      meeting_id?: number
      title?: string
      description?: string
      assignee?: string | null
      start_date?: string | null
      end_date?: string | null
      order?: number
    }
  ) {
    const body: Record<string, unknown> = {
      ...patch,
      version: Number(patch.version)
    }
    if (patch.meeting_id) {
      body.meeting_id = Number(patch.meeting_id)
    } else {
      delete body.meeting_id
    }
    return apiRequest<Milestone>(`/api/milestones/${Number(id)}`, {
      method: 'PATCH',
      body
    })
  },
  deleteMilestone(id: number, version: number, meetingId?: number) {
    const body: Record<string, unknown> = { version: Number(version) }
    if (meetingId) body.meeting_id = Number(meetingId)
    return apiRequest<void>(`/api/milestones/${Number(id)}`, {
      method: 'DELETE',
      body
    })
  },

  projectExportUrl(projectId: number): string {
    return buildApiUrl(`/api/projects/${projectId}/export`)
  },

  // Todos
  listTodos(query?: TodoListQuery, mode: ListRead = 'fresh') {
    return apiRequest<Todo[]>('/api/todos', {
      listRead: mode,
      query: query
        ? {
            include_verification: query.include_verification ? 1 : undefined,
            project_id: query.project_id ? Number(query.project_id) : undefined,
            scope: query.scope || undefined,
            others_only: query.others_only ? 1 : undefined,
            status: query.status || undefined,
            assignee: query.assignee || undefined,
            priority: query.priority || undefined,
            q: query.q?.trim() || undefined,
            overdue: query.overdue ? 1 : undefined,
            blocked: query.blocked ? 1 : undefined,
            include_done: query.include_done ? 1 : undefined
          }
        : undefined
    })
  },
  todosTemplateUrl(scope?: TodoImportScope): string {
    return buildApiUrl('/api/todos/import/template', scope)
  },
  previewTodosExcel(file: File, signal?: AbortSignal, scope?: TodoImportScope) {
    const body = new FormData()
    body.append('file', file)
    return apiRequest<TodoImportResult>('/api/todos/import/excel', {
      method: 'POST',
      query: { mode: 'preview', ...scope },
      body,
      signal
    })
  },
  commitTodosExcel(file: File, previewKey: string, scope?: TodoImportScope) {
    const body = new FormData()
    body.append('file', file)
    body.append('preview_key', previewKey)
    return apiRequest<TodoImportResult>('/api/todos/import/excel', {
      method: 'POST',
      query: { mode: 'commit', ...scope },
      body
    })
  },
  todosExportUrl(query?: TodoListQuery): string {
    return buildApiUrl(
      '/api/todos/export',
      query
        ? {
            scope: query.scope || undefined,
            others_only: query.others_only ? 1 : undefined,
            project_id: query.project_id ? Number(query.project_id) : undefined,
            status: query.status || undefined,
            assignee: query.assignee || undefined,
            priority: query.priority || undefined,
            q: query.q?.trim() || undefined,
            overdue: query.overdue ? 1 : undefined,
            blocked: query.blocked ? 1 : undefined,
            include_done: query.include_done ? 1 : undefined,
            date_by: query.date_by,
            date_from: query.date_from,
            date_to: query.date_to
          }
        : undefined
    )
  },
  createTodo(payload: {
    milestone_id: number
    title: string
    assignee: string
    description?: string
    progress?: string
    outcome?: string
    impact?: string
    next_steps?: string
    start_date?: string | null
    end_date?: string | null
    priority?: TodoPriority
    status?: TodoStatus
    block_reason?: string
    meeting_id?: number
  }) {
    const body: Record<string, unknown> = {
      ...payload,
      milestone_id: Number(payload.milestone_id)
    }
    if (payload.meeting_id) body.meeting_id = Number(payload.meeting_id)
    return apiRequest<Todo>('/api/todos', {
      method: 'POST',
      body
    })
  },
  updateTodo(
    id: number,
    patch: {
      version: number
      milestone_id?: number
      title?: string
      description?: string
      progress?: string
      outcome?: string
      impact?: string
      next_steps?: string
      assignee?: string
      start_date?: string | null
      end_date?: string | null
      priority?: TodoPriority
      status?: TodoStatus
      block_reason?: string
      meeting_id?: number
    }
  ) {
    const body: Record<string, unknown> = {
      ...patch,
      version: Number(patch.version)
    }
    if (patch.milestone_id !== undefined) body.milestone_id = Number(patch.milestone_id)
    if (patch.meeting_id) body.meeting_id = Number(patch.meeting_id)
    return apiRequest<Todo>(`/api/todos/${Number(id)}`, {
      method: 'PATCH',
      body
    })
  },
  deleteTodo(id: number, version: number, meetingId?: number) {
    const body: Record<string, unknown> = { version: Number(version) }
    if (meetingId) body.meeting_id = Number(meetingId)
    return apiRequest<Todo | void>(`/api/todos/${Number(id)}`, {
      method: 'DELETE',
      body
    })
  },

  // Meetings
  listMeetings(mode: ListRead = 'fresh') {
    return apiRequest<Meeting[]>('/api/meetings', { listRead: mode })
  },
  listMeetingsPage(params: MeetingPageQuery) {
    return apiRequest<MeetingPageResponse>('/api/meetings', {
      query: {
        page: Math.max(1, Math.floor(Number(params.page) || 1)),
        page_size: params.page_size ? Math.min(100, Math.max(1, Math.floor(Number(params.page_size)))) : 15,
        voided: params.voided ? 1 : undefined,
        kind: params.kind || undefined,
        status: params.status || undefined,
        range: params.range && params.range !== 'all' ? params.range : undefined,
        q: params.q?.trim() || undefined
      },
      signal: params.signal
    })
  },
  deleteMeeting(id: number, version: number) {
    return apiRequest<void>(`/api/meetings/${Number(id)}`, { method: 'DELETE', body: { version } })
  },
  voidMeeting(id: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/void`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },
  restoreMeeting(id: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/restore`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },
  previewMeeting(params: { kind: MeetingKind; start_date: string; end_date: string }) {
    return apiRequest<MeetingPreviewResponse>('/api/meetings/preview', {
      query: params
    })
  },
  createMeeting(payload: MeetingCreatePayload) {
    const body: Record<string, unknown> = { ...payload }
    if (payload.summary_ids !== undefined) {
      body.summary_ids = payload.summary_ids.map((x) => Number(x))
    }
    return apiRequest<Meeting & { initial_agenda_saved?: boolean }>('/api/meetings', {
      method: 'POST',
      body
    })
  },
  getMeeting(id: number, signal?: AbortSignal, previous: Meeting | null = null) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}`, {
      signal, revalidate: previous?.id === id ? previous : null
    })
  },
  updateMeeting(
    id: number,
    patch: {
      version: number
      title?: string
      kind?: MeetingKind
      start_date?: string
      end_date?: string
      scheduled_at?: string | null
      place?: string
      attendees?: string[]
    }
  ) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}`, {
      method: 'PATCH',
      body: { ...patch, version: Number(patch.version) }
    })
  },
  updateAgenda(id: number, payload: MeetingAgenda & { version: number }) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/agenda`, {
      method: 'POST',
      body: {
        version: Number(payload.version),
        items: payload.items.map((it) => ({
          project_id: Number(it.project_id),
          minutes: Number(it.minutes),
          // Omitted keeps the existing selection. [] explicitly restores automatic collection.
          ...(it.event_ids !== undefined
            ? { event_ids: it.event_ids.map((x) => Number(x)) }
            : {})
        })),
        excluded_ids: payload.excluded_ids.map((x) => Number(x))
      }
    })
  },
  lockMeeting(id: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/lock`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },
  startMeeting(id: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/start`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },
  endMeeting(id: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/end`, {
      method: 'POST',
      body: { version: Number(version) }
    })
  },
  presentProject(id: number, projectId: number, version: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/present`, {
      method: 'POST',
      body: {
        project_id: Number(projectId),
        version: Number(version)
      }
    })
  },
  submitReport(
    id: number,
    payload: {
      project_id: number
      progress?: string
      risk?: string
      plans?: string
      conclusion: string
      submitted?: boolean
      version: number
      report_version?: number
    }
  ) {
    const body: Record<string, unknown> = {
      project_id: Number(payload.project_id),
      progress: payload.progress,
      risk: payload.risk,
      conclusion: payload.conclusion,
      submitted: payload.submitted,
      version: Number(payload.version),
      report_version: Number(payload.report_version ?? 0)
    }
    if (payload.plans !== undefined) {
      body.plans = payload.plans
    }
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/report`, {
      method: 'POST',
      body
    })
  },

  // Minutes
  getMinutes(
    id: number,
    edition: MinutesEdition,
    options?: { revision?: number; sections?: number[]; signal?: AbortSignal }
  ) {
    return apiRequest<MinutesResponse>(`/api/meetings/${Number(id)}/minutes`, {
      query: {
        edition,
        revision: options?.revision && options.revision > 0 ? Number(options.revision) : undefined,
        sections: options?.sections !== undefined ? options.sections.join(',') : undefined
      },
      signal: options?.signal
    })
  },
  getMinutesDocxUrl(
    id: number,
    edition: MinutesEdition,
    options?: { revision?: number; sections?: number[] }
  ): string {
    return buildUrl(`/api/meetings/${Number(id)}/minutes`, {
      edition,
      format: 'docx',
      revision: options?.revision && options.revision > 0 ? Number(options.revision) : undefined,
      sections: options?.sections !== undefined ? options.sections.join(',') : undefined
    })
  },
  reviseMinutes(
    id: number,
    edition: MinutesEdition,
    payload: { base_revision: number; sections: MinutesSection[] }
  ) {
    return apiRequest<MinutesResponse>(`/api/meetings/${Number(id)}/minutes`, {
      method: 'PATCH',
      query: { edition },
      body: {
        base_revision: Number(payload.base_revision),
        sections: payload.sections.map((sec) => ({
          heading: sec.heading,
          lines: sec.lines
        }))
      }
    })
  },

  // Audit
  listAudit(query?: {
    before_id?: number
    limit?: number
    actor?: string
    action?: string
    object_type?: string
    result?: string
    start_date?: string
    end_date?: string
  }) {
    return apiRequest<AuditEntry[]>('/api/audit', { query })
  },

  // Jira
  jiraStatuses(todoIds: number[], taskIds: number[], signal: AbortSignal) {
    return apiRequest<{ todos: JiraStatusRecord[]; tasks: JiraStatusRecord[] }>('/api/jira/statuses', {
      query: {
        todo_ids: todoIds.length ? todoIds.join(',') : undefined,
        task_ids: taskIds.length ? taskIds.join(',') : undefined
      },
      signal
    })
  },
  listJiraSystems() {
    return apiRequest<{ configured: boolean; systems: { systemId: string; systemName: string }[] }>('/api/jira/systems')
  },
  getJiraCreateOptions() {
    return apiRequest<{ categories: string[]; default_project_key: string; create_url_configured: boolean }>('/api/jira/create-options')
  },
  submitJira(todoIds: number[], options?: Record<number, JiraCreateOptions>, meetingId?: number, openOnly = false) {
    return apiRequest<JiraSubmitResultItem[]>('/api/jira/submit', {
      method: 'POST',
      body: { todo_ids: todoIds.map((x) => Number(x)), options, meeting_id: meetingId, open_only: openOnly || undefined }
    })
  },
  getJiraVerification(todoId: number, signal?: AbortSignal) {
    return apiRequest<JiraVerificationRequest>(`/api/jira/verification/${todoId}`, { signal })
  },
  lookupJiraVerification(todoId: number, token: string, jiraKey: string, signal?: AbortSignal) {
    return apiRequest<JiraVerifiedIssue>(`/api/jira/verification/${todoId}`, {
      method: 'POST', body: { action: 'lookup', token, jira_key: jiraKey }, signal
    })
  },
  resolveJiraVerification(todoId: number, decision: JiraVerificationDecision) {
    return apiRequest<JiraVerificationResult>(`/api/jira/verification/${todoId}`, {
      method: 'POST', body: decision
    })
  },
  retryJira(todoIds: number[]) {
    return apiRequest<JiraSubmitResultItem[]>('/api/jira/retry', {
      method: 'POST',
      body: { todo_ids: todoIds.map((x) => Number(x)) }
    })
  },

  // Project Events (事件维护)
  listProjectEvents(
    projectId: number,
    query?: {
      q?: string
      mine?: 1 | boolean
      start_date?: string
      end_date?: string
      source?: ProjectEventSource | string
    }
  ) {
    return apiRequest<ProjectEvent[]>(`/api/projects/${Number(projectId)}/events`, {
      query: query
        ? {
            q: query.q?.trim() || undefined,
            mine: query.mine ? 1 : undefined,
            start_date: query.start_date || undefined,
            end_date: query.end_date || undefined,
            source: query.source || undefined
          }
        : undefined
    })
  },
  createProjectEvent(
    projectId: number,
    payload: {
      title: string
      description: string
      detail_url?: string
      occurred_at?: string | null
    }
  ) {
    const body: Record<string, unknown> = {
      title: payload.title,
      description: payload.description,
      detail_url: payload.detail_url ?? ''
    }
    if (payload.occurred_at !== undefined) {
      body.occurred_at = payload.occurred_at
    }
    return apiRequest<ProjectEvent>(`/api/projects/${Number(projectId)}/events`, {
      method: 'POST',
      body
    })
  },
  updateProjectEvent(
    projectId: number,
    eventId: number,
    patch: {
      version: number
      title?: string
      description?: string
      detail_url?: string
      occurred_at?: string | null
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(patch.version)
    }
    if (patch.title !== undefined) body.title = patch.title
    if (patch.description !== undefined) body.description = patch.description
    if (patch.detail_url !== undefined) body.detail_url = patch.detail_url
    if (patch.occurred_at !== undefined) body.occurred_at = patch.occurred_at
    return apiRequest<ProjectEvent>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}`,
      {
        method: 'PATCH',
        body
      }
    )
  },
  initialEventCollection(projectId: number) {
    return apiRequest<{ total: number; pending: number; failed: number; skipped: number; configured: boolean }>(
      `/api/projects/${Number(projectId)}/events/initial-status`
    )
  },
  collectProjectEvents(projectId: number, systemId: string, start: string, end: string) {
    return apiRequest<{ received: number; added: number; existing: number; skipped: number }>(
      `/api/projects/${projectId}/events/collect`,
      { method: 'POST', body: { system_id: systemId, start_time: start, end_time: end } }
    )
  },
  projectEventsExportUrl(projectId: number, query: { start_date: string; end_date: string }): string {
    return buildApiUrl(`/api/projects/${Number(projectId)}/events/export`, {
      start_date: query.start_date,
      end_date: query.end_date
    })
  },
  deleteProjectEvent(projectId: number, eventId: number, version: number) {
    return apiRequest<void>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}`,
      {
        method: 'DELETE',
        body: { version: Number(version) }
      }
    )
  },

  // Event Remediation (事件整改)
  listProjectRemediations(projectId: number) {
    return apiRequest<EventRemediationListItem[]>(
      `/api/projects/${Number(projectId)}/remediations`
    )
  },
  getEventRemediation(projectId: number, eventId: number) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/remediation`
    )
  },
  updateEventRemediation(
    projectId: number,
    eventId: number,
    patch: {
      version: number
      owner?: string
      short_plan?: string
      long_plan?: string
      archived?: boolean
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(patch.version)
    }
    if (patch.owner !== undefined) body.owner = patch.owner
    if (patch.short_plan !== undefined) body.short_plan = patch.short_plan
    if (patch.long_plan !== undefined) body.long_plan = patch.long_plan
    if (patch.archived !== undefined) body.archived = Boolean(patch.archived)
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/remediation`,
      {
        method: 'PATCH',
        body
      }
    )
  },
  submitRemediationJira(projectId: number, eventId: number, taskId: number, version: number,
                        retry: boolean, options?: JiraCreateOptions, meetingId?: number) {
    return apiRequest<JiraSubmitResultItem>(
      `/api/projects/${projectId}/events/${eventId}/remediation/tasks/${taskId}/jira`,
      { method: 'POST', body: { version, retry, options, meeting_id: meetingId } }
    )
  },
  // Incident Report 7-Step Lifecycle & AI Quality Review
  saveIncidentReport(
    projectId: number,
    eventId: number,
    payload: {
      version: number
      scenario?: string
      conclusion?: string
      handling?: string
      short_plan?: string
      long_plan?: string
      short_plan_items?: IncidentPlanItem[]
      long_plan_items?: IncidentPlanItem[]
      impact_scope?: string
      timeline?: IncidentTimelineEntry[]
      analysis_path?: string
      quality_items?: Array<{ key: string; answer: boolean | 'na' }>
    }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report`,
      { method: 'PATCH', body: payload }
    )
  },
  aiDraftIncidentReport(
    projectId: number,
    eventId: number,
    payload: { version: number; model_id?: string }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/ai-draft`,
      { method: 'POST', body: payload }
    )
  },
  sreApproveIncidentReport(
    projectId: number,
    eventId: number,
    payload: { version: number; note?: string; auto_ai_review?: boolean; model_id?: string }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/sre-approve`,
      { method: 'POST', body: payload }
    )
  },
  aiReviewIncidentReport(
    projectId: number,
    eventId: number,
    payload: { version: number; model_id?: string }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/ai-review`,
      { method: 'POST', body: payload }
    )
  },
  saveIncidentQualityReview(
    projectId: number,
    eventId: number,
    payload: {
      version: number
      items: Array<{ key: string; answer: boolean | 'na'; reason?: string }>
      summary?: string
    }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/quality-review`,
      { method: 'POST', body: payload }
    )
  },
  groupReviewIncidentReport(
    projectId: number,
    eventId: number,
    payload: { version: number; decision: 'approve' | 'reject'; comment?: string; participants?: string[] }
  ) {
    return apiRequest<EventRemediationDetail>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/group-review`,
      { method: 'POST', body: payload }
    )
  },
  aiExtractIncidentTasks(
    projectId: number,
    eventId: number,
    payload?: {
      short_plan?: string
      long_plan?: string
      short_plan_items?: IncidentPlanItem[]
      long_plan_items?: IncidentPlanItem[]
      model_id?: string
    }
  ) {
    return apiRequest<IncidentAiTasksResponse>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/ai-tasks`,
      { method: 'POST', body: payload || {} }
    )
  },
  batchCreateIncidentTasks(
    projectId: number,
    eventId: number,
    tasks: IncidentBatchTaskItem[],
    version?: number
  ) {
    const body: Record<string, unknown> = { tasks }
    if (version !== undefined && version !== null) {
      body.version = Number(version)
    }
    return apiRequest<IncidentBatchTasksResponse>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/batch-tasks`,
      { method: 'POST', body }
    )
  },
  createIncidentPlanItemTask(
    projectId: number,
    eventId: number,
    payload: {
      version?: number
      plan: EventRemediationPlanType
      index?: number
      item: {
        title: string
        assignee: string
        start_date: string
        end_date: string
        priority: TodoPriority
        jira_key?: string
      }
      create_jira?: boolean
      jira_options?: JiraCreateOptions
    }
  ) {
    return apiRequest<IncidentPlanItemTaskResponse>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/plan-item-task`,
      { method: 'POST', body: payload }
    )
  },
  incidentReportExportUrl(projectId: number, eventId: number, format: 'md' | 'docx' = 'md') {
    return buildApiUrl(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/report/export?format=${format}`
    )
  },
  createEventRemediationTask(
    projectId: number,
    eventId: number,
    payload: {
      plan: EventRemediationPlanType
      title: string
      assignee: string
      priority: TodoPriority
      due_date: string | null
      block_reason: string
    }
  ) {
    return apiRequest<EventRemediationTask>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/remediation/tasks`,
      {
        method: 'POST',
        body: {
          plan: payload.plan,
          title: payload.title,
          assignee: payload.assignee,
          priority: payload.priority,
          due_date: payload.due_date,
          block_reason: payload.block_reason
        }
      }
    )
  },
  updateEventRemediationTask(
    projectId: number,
    eventId: number,
    taskId: number,
    patch: {
      version: number
      plan?: EventRemediationPlanType
      title?: string
      assignee?: string
      priority?: TodoPriority
      due_date?: string | null
      block_reason?: string
      done?: boolean
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(patch.version)
    }
    if (patch.plan !== undefined) body.plan = patch.plan
    if (patch.title !== undefined) body.title = patch.title
    if (patch.assignee !== undefined) body.assignee = patch.assignee
    if (patch.priority !== undefined) body.priority = patch.priority
    if (patch.due_date !== undefined) body.due_date = patch.due_date
    if (patch.block_reason !== undefined) body.block_reason = patch.block_reason
    if (patch.done !== undefined) body.done = Boolean(patch.done)
    return apiRequest<EventRemediationTask>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/remediation/tasks/${Number(taskId)}`,
      {
        method: 'PATCH',
        body
      }
    )
  },
  deleteEventRemediationTask(
    projectId: number,
    eventId: number,
    taskId: number,
    version: number
  ) {
    return apiRequest<void>(
      `/api/projects/${Number(projectId)}/events/${Number(eventId)}/remediation/tasks/${Number(taskId)}`,
      {
        method: 'DELETE',
        body: { version: Number(version) }
      }
    )
  },

  // Quarterly Summaries (季度总结)
  listQuarterlyProjects(signal?: AbortSignal) {
    return apiRequest<QuarterlyProjectOption[]>('/api/quarterly/projects', { signal })
  },
  checkQuarterlyAccess(projectId: number | null, signal: AbortSignal) {
    return apiRequest<{ viewer: string; can_write: boolean }>('/api/quarterly/access', {
      query: { project_id: projectId ?? undefined },
      signal
    })
  },
  getQuarterlySummary(
    params: {
      scope: QuarterlyScope
      year: number
      quarter: number
      project_id?: number | null
      edition?: number | null
    },
    signal?: AbortSignal
  ) {
    const scopePath = params.scope === 'project' ? 'project' : 'personal'
    return apiRequest<QuarterlySummaryResponse>(
      `/api/quarterly/${scopePath}/${Number(params.year)}/${Number(params.quarter)}`,
      {
        query: {
          project_id:
            params.scope === 'project' && params.project_id ? Number(params.project_id) : undefined,
          edition: params.edition && params.edition > 0 ? Number(params.edition) : undefined
        },
        signal
      }
    )
  },
  getQuarterlyEvidence(
    params: {
      scope: QuarterlyScope
      year: number
      quarter: number
      project_id?: number | null
      edition?: number | null
      filter?: string
      page?: number
      page_size?: number
    },
    signal?: AbortSignal
  ) {
    const scopePath = params.scope === 'project' ? 'project' : 'personal'
    return apiRequest<QuarterlyEvidenceResponse>(
      `/api/quarterly/${scopePath}/${Number(params.year)}/${Number(params.quarter)}/evidence`,
      {
        query: {
          project_id:
            params.scope === 'project' && params.project_id ? Number(params.project_id) : undefined,
          edition: params.edition && params.edition > 0 ? Number(params.edition) : undefined,
          filter: params.filter || 'all',
          page: Math.max(1, Math.floor(Number(params.page) || 1)),
          page_size: params.page_size
            ? Math.min(50, Math.max(1, Math.floor(Number(params.page_size))))
            : 5
        },
        signal
      }
    )
  },
  mutateQuarterlySummary(
    params: {
      scope: QuarterlyScope
      year: number
      quarter: number
      project_id?: number | null
    },
    payload: QuarterlyWritePayload
  ) {
    const scopePath = params.scope === 'project' ? 'project' : 'personal'
    return apiRequest<QuarterlySummaryResponse>(
      `/api/quarterly/${scopePath}/${Number(params.year)}/${Number(params.quarter)}`,
      {
        method: 'POST',
        query: {
          project_id:
            params.scope === 'project' && params.project_id ? Number(params.project_id) : undefined
        },
        body: {
          ...payload,
          version: Number(payload.version)
        }
      }
    )
  },
  quarterlyExportUrl(params: {
    scope: QuarterlyScope
    year: number
    quarter: number
    project_id?: number | null
    edition?: number | null
  }): string {
    const scopePath = params.scope === 'project' ? 'project' : 'personal'
    return buildUrl(
      `/api/quarterly/${scopePath}/${Number(params.year)}/${Number(params.quarter)}/export`,
      {
        project_id:
          params.scope === 'project' && params.project_id ? Number(params.project_id) : undefined,
        edition: params.edition && params.edition > 0 ? Number(params.edition) : undefined
      }
    )
  },

  // Unified Work Items (普通待办 + 短期整改 + 长期整改)
  listWorkItems(query?: WorkItemListQuery, signal?: AbortSignal) {
    return apiRequest<WorkItem[]>('/api/work-items', {
      query: query
        ? {
            scope: query.scope || undefined,
            others_only: query.others_only ? 1 : undefined,
            project_id: query.project_id ? Number(query.project_id) : undefined,
            archived: query.archived ? 1 : undefined,
            kind: query.kind && query.kind !== 'all' ? query.kind : query.kind === 'all' ? 'all' : undefined,
            status: query.status || undefined,
            priority: query.priority || undefined,
            filter: query.filter || undefined,
            assignee: query.assignee || undefined,
            q: query.q?.trim() || undefined,
            date_by: query.date_by || undefined,
            date_from: query.date_by === 'unscheduled' ? undefined : query.date_from || undefined,
            date_to: query.date_by === 'unscheduled' ? undefined : query.date_to || undefined
          }
        : undefined,
      signal
    })
  },
  workItemsExportUrl(query?: WorkItemListQuery): string {
    return buildUrl(
      '/api/work-items/export',
      query
        ? {
            scope: query.scope || undefined,
            others_only: query.others_only ? 1 : undefined,
            project_id: query.project_id ? Number(query.project_id) : undefined,
            archived: query.archived ? 1 : undefined,
            kind: query.kind || undefined,
            status: query.status || undefined,
            priority: query.priority || undefined,
            filter: query.filter || undefined,
            assignee: query.assignee || undefined,
            q: query.q?.trim() || undefined,
            date_by: query.date_by || undefined,
            date_from: query.date_by === 'unscheduled' ? undefined : query.date_from || undefined,
            date_to: query.date_by === 'unscheduled' ? undefined : query.date_to || undefined
          }
        : undefined
    )
  },
  listWorkItemProjectCounts(
    query: Pick<WorkItemListQuery, 'date_by' | 'date_from' | 'date_to'>,
    signal?: AbortSignal
  ) {
    return apiRequest<WorkItemProjectCount[]>('/api/work-items/project-counts', {
      query: {
        date_by: query.date_by || undefined,
        date_from: query.date_by === 'unscheduled' ? undefined : query.date_from || undefined,
        date_to: query.date_by === 'unscheduled' ? undefined : query.date_to || undefined
      },
      signal
    })
  },

  // Workbench, Analytics, Meeting Conclusion Links & System Status
  getWorkbenchOverview(signal?: AbortSignal) {
    return apiRequest<WorkbenchOverviewResponse>('/api/workbench', { signal })
  },
  getAnalyticsOverview(
    query?: Record<string, string | number | undefined>,
    signal?: AbortSignal
  ) {
    return apiRequest<AnalyticsOverviewResponse>('/api/analytics', { query, signal })
  },
  mutateMeetingConclusionLink(meetingId: number, payload: MeetingConclusionLinkPayload) {
    return apiRequest<Meeting>(`/api/meetings/${Number(meetingId)}/conclusion-links`, {
      method: 'POST',
      body: {
        ...payload,
        project_id: Number(payload.project_id),
        version: Number(payload.version)
      }
    })
  },
  getSystemStatus(signal?: AbortSignal) {
    return apiRequest<SystemStatusResponse>('/api/system/status', { signal })
  },
  getSprintBoard(
    projectId?: number,
    options?: { allScope?: boolean; signal?: AbortSignal } | AbortSignal
  ) {
    let signal: AbortSignal | undefined
    let allScope: number | undefined
    if (options) {
      if (typeof AbortSignal !== 'undefined' && options instanceof AbortSignal) {
        signal = options
      } else if (!('aborted' in options)) {
        signal = options.signal
        allScope = options.allScope ? 1 : undefined
      } else {
        signal = options
      }
    }
    return apiRequest<SprintBoardResponse>('/api/sprints/board', {
      query: {
        project_id: projectId ? Number(projectId) : undefined,
        all_scope: allScope
      },
      signal
    })
  },

  // AI Writing Preview, Work Summary Center & Writing Settings
  async verifyWritingViewer(expected: Person | null, signal?: AbortSignal) {
    const { user } = await apiRequest<{ user: Person | null }>('/api/session', { signal })
    if (!user?.active || !expected || user.id !== expected.id || user.role !== expected.role) {
      throw new ApiError('当前登录账号或权限已变化，请刷新页面后重试。', 403)
    }
  },

  generateWritingPreview(payload: WritingGeneratePayload, signal?: AbortSignal) {
    const body: Record<string, unknown> = {
      scene: payload.scene
    }
    if (payload.layout) body.layout = payload.layout
    if (payload.model_id) body.model_id = payload.model_id
    if (payload.scope) body.scope = payload.scope
    if (payload.project_id && Number(payload.project_id) > 0) body.project_id = Number(payload.project_id)
    if (payload.meeting_id && Number(payload.meeting_id) > 0) body.meeting_id = Number(payload.meeting_id)
    if (payload.event_id && Number(payload.event_id) > 0) body.event_id = Number(payload.event_id)
    if (payload.todo_id && Number(payload.todo_id) > 0) body.todo_id = Number(payload.todo_id)
    if (payload.task_id && Number(payload.task_id) > 0) body.task_id = Number(payload.task_id)
    if (payload.note_id && Number(payload.note_id) > 0) body.note_id = Number(payload.note_id)
    if (Array.isArray(payload.note_ids) && payload.note_ids.length > 0) {
      body.note_ids = payload.note_ids.map((x) => Number(x)).filter((x) => x > 0)
    }
    if (payload.draft_title !== undefined && payload.draft_title !== '') body.draft_title = payload.draft_title
    if (payload.draft_content !== undefined && payload.draft_content !== '') body.draft_content = payload.draft_content
    if (payload.draft_name !== undefined && payload.draft_name !== '') body.draft_name = payload.draft_name
    if (payload.draft_message !== undefined && payload.draft_message !== '') body.draft_message = payload.draft_message
    if (payload.custom_instruction !== undefined && payload.custom_instruction !== '') {
      body.custom_instruction = payload.custom_instruction
    }
    if (payload.rule_id && Number(payload.rule_id) > 0) body.rule_id = Number(payload.rule_id)
    if (payload.edition === 'execution' || payload.edition === 'km') body.edition = payload.edition
    if (payload.revision && Number(payload.revision) > 0) body.revision = Math.floor(Number(payload.revision))
    if (payload.start_date && payload.end_date) {
      body.start_date = payload.start_date
      body.end_date = payload.end_date
    }
    if (payload.period) body.period = payload.period
    if (payload.style) body.style = payload.style
    if (payload.action) body.action = payload.action
    if (payload.section) body.section = payload.section
    if (payload.text !== undefined && payload.text !== '') body.text = payload.text
    if ((payload.scene === 'todos' || payload.scene === 'screen') && payload.filters) {
      const cleanFilters: Record<string, string> = {}
      for (const [k, v] of Object.entries(payload.filters)) {
        if (v !== undefined && v !== null && String(v) !== '') {
          cleanFilters[k] = String(v)
        }
      }
      if (Object.keys(cleanFilters).length > 0) {
        body.filters = cleanFilters
      }
    }
    return apiRequest<WritingGenerateResponse>('/api/writing/generate', {
      method: 'POST',
      body,
      signal
    })
  },
  listWritingReports(signal?: AbortSignal) {
    return apiRequest<SummaryHistoryItem[]>('/api/writing/reports?include_quarterly=1', { signal })
  },
  getWritingReport(id: number, signal?: AbortSignal) {
    return apiRequest<WritingReportDetail>(`/api/writing/reports/${Number(id)}`, { signal })
  },
  createWritingReport(payload: { document: WritingGenerateResponse; request_id: string }) {
    return apiRequest<WritingReportDetail>('/api/writing/reports', {
      method: 'POST',
      body: {
        document: payload.document,
        request_id: payload.request_id
      }
    })
  },
  mutateWritingReport(
    id: number,
    payload: {
      version: number
      action: WritingReportAction
      document?: WritingGenerateResponse
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(payload.version),
      action: payload.action
    }
    if (payload.document !== undefined) {
      body.document = payload.document
    }
    return apiRequest<WritingReportDetail>(`/api/writing/reports/${Number(id)}`, {
      method: 'POST',
      body
    })
  },
  writingReportExportUrl(id: number): string {
    return buildUrl(`/api/writing/reports/${Number(id)}/export`)
  },
  getWritingSettings(signal?: AbortSignal) {
    return apiRequest<WritingSettingsResponse>('/api/writing/settings', { signal })
  },
  saveWritingSettings(payload: WritingSettingsSavePayload) {
    return apiRequest<WritingSettingsResponse>('/api/writing/settings', {
      method: 'POST',
      body: {
        version: Number(payload.version),
        enabled_scenes: payload.enabled_scenes,
        schedules: payload.schedules.map((s) => ({
          key: s.key,
          enabled: Boolean(s.enabled),
          time: s.time
        }))
      }
    })
  }
}
