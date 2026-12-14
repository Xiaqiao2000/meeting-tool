import { clearListReads, readList, type ListRead } from './listReads'
import { csrfCookieName, withAppBase } from '@/utils/basePath'
import type { LoginChallenge } from './loginEncryption'
import type {
  AuditEntry,
  AuthMode,
  EventRemediationDetail,
  EventRemediationListItem,
  EventRemediationPlanType,
  EventRemediationTask,
  Group,
  JiraCreateOptions,
  JiraSubmitResultItem,
  Meeting,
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
  ProjectListItem,
  ProjectNote,
  ProjectNoteCategory,
  ProjectSummary,
  ProjectSummaryOverview,
  ProjectTimelineEntry,
  ProjectStatus,
  SystemRole,
  Todo,
  TodoImportResult,
  TodoImportScope,
  TodoListQuery,
  TodoPriority,
  TodoStatus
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
}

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
  updatePerson(
    username: string,
    patch: {
      role?: SystemRole
      active?: boolean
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

  // Project Notes (项目留言板)
  listProjectNotes(
    projectId: number,
    query?: {
      q?: string
      category?: ProjectNoteCategory | ''
      pinned?: 1 | boolean
    }
  ) {
    return apiRequest<ProjectNote[]>(`/api/projects/${Number(projectId)}/notes`, {
      query: query
        ? {
            q: query.q?.trim() || undefined,
            category: query.category || undefined,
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
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(payload.version)
    }
    if (payload.title !== undefined) body.title = payload.title
    if (payload.category !== undefined) body.category = payload.category
    if (payload.content !== undefined) body.content = payload.content
    if (payload.pinned !== undefined) body.pinned = Boolean(payload.pinned)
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
    note: { id?: number; version?: number; title: string; content: string; category: ProjectNoteCategory; pinned?: boolean },
    files: File[],
    remove: number[]
  ) {
    const body = new FormData()
    body.append('note', JSON.stringify({ ...note, remove }))
    for (const file of files) body.append('file', file)
    return apiRequest<ProjectNote>(`/api/projects/${Number(projectId)}/notes/save`, { method: 'POST', body })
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
            include_done: query.include_done ? 1 : undefined
          }
        : undefined
    )
  },
  createTodo(payload: {
    milestone_id: number
    title: string
    assignee: string
    description?: string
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
    return apiRequest<Meeting>('/api/meetings', {
      method: 'POST',
      body
    })
  },
  getMeeting(id: number) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}`)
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
  updateAgenda(
    id: number,
    payload: {
      version: number
      items: Array<{ project_id: number; minutes: number }>
      excluded_ids: number[]
    }
  ) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/agenda`, {
      method: 'POST',
      body: {
        version: Number(payload.version),
        items: payload.items.map((it) => ({
          project_id: Number(it.project_id),
          minutes: Number(it.minutes)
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
      conclusion: string
      submitted?: boolean
      version: number
      report_version?: number
    }
  ) {
    return apiRequest<Meeting>(`/api/meetings/${Number(id)}/report`, {
      method: 'POST',
      body: {
        project_id: Number(payload.project_id),
        progress: payload.progress,
        risk: payload.risk,
        conclusion: payload.conclusion,
        submitted: payload.submitted,
        version: Number(payload.version),
        report_version: Number(payload.report_version ?? 0)
      }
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
  listJiraSystems() {
    return apiRequest<{ configured: boolean; systems: { systemId: string; systemName: string }[] }>('/api/jira/systems')
  },
  getJiraCreateOptions() {
    return apiRequest<{ categories: string[]; default_project_key: string; create_url_configured: boolean }>('/api/jira/create-options')
  },
  submitJira(todoIds: number[], options?: Record<number, JiraCreateOptions>, meetingId?: number) {
    return apiRequest<JiraSubmitResultItem[]>('/api/jira/submit', {
      method: 'POST',
      body: { todo_ids: todoIds.map((x) => Number(x)), options, meeting_id: meetingId }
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
    }
  ) {
    const body: Record<string, unknown> = {
      version: Number(patch.version)
    }
    if (patch.owner !== undefined) body.owner = patch.owner
    if (patch.short_plan !== undefined) body.short_plan = patch.short_plan
    if (patch.long_plan !== undefined) body.long_plan = patch.long_plan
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
  }
}
