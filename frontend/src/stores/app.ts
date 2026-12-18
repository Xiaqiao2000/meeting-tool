import { computed, nextTick, reactive } from 'vue'
import { api, apiRequest, ApiError, buildApiUrl, getCookie, setForbiddenHandler } from '@/api/client'
import { clearListReads, seedList } from '@/api/listReads'
import type {
  AuthMode,
  Group,
  Meeting,
  Person,
  Project,
  ProjectEvent,
  ProjectListItem,
  SystemRole,
  Todo
} from '@/api/types'
import { appBasePath, csrfCookieName } from '@/utils/basePath'
import { isReservedAdminAccount } from '@/utils/format'
import { canDeleteJiraTodo } from '@/utils/jiraActions'

export interface ToastMessage {
  id: number
  text: string
  type: 'info' | 'success' | 'error'
}

export type LiveSyncKind =
  | 'todo'
  | 'project'
  | 'meeting'
  | 'present'
  | 'catalog'
  | 'event'
  | 'summary'
  | 'quarterly'
  | 'writing'
  | 'knowledge'

export interface LiveSyncEvent {
  kind: LiveSyncKind
  meetingId?: number
  projectId?: number
  at: number
}

export interface ActiveEntityContext {
  project: { id: number; name: string } | null
  meeting: { id: number; title: string } | null
}

export interface AssistantProjectSummaryRequest {
  seq: number
  projectId: number
  projectName: string
  question: string
}

const state = reactive({
  initialized: false,
  authMode: 'local' as AuthMode,
  feedbackUrl: '',
  sessionError: '',
  user: null as Person | null,
  people: [] as Person[],
  groups: [] as Group[],
  toasts: [] as ToastMessage[]
})

export const activeEntityContext = reactive<ActiveEntityContext>({
  project: null,
  meeting: null
})

export const assistantRequest = reactive<AssistantProjectSummaryRequest>({
  seq: 0,
  projectId: 0,
  projectName: '',
  question: ''
})

export function requestProjectSummary(project: Pick<Project, 'id' | 'name'>) {
  if (!project?.id) return
  assistantRequest.projectId = project.id
  assistantRequest.projectName = project.name || `项目 #${project.id}`
  assistantRequest.question = `一键总结项目「${assistantRequest.projectName}」：输出里程碑总数与进展、待办总数与完成率、临期与逾期及阻塞统计，并给出下一步行动建议`
  assistantRequest.seq += 1
}

export function sortProjectsByGroup<T extends Pick<Project, 'id' | 'group_id'> & { stats?: { overdue?: number; open?: number } }>(
  items: T[]
): T[] {
  const rankMap = new Map<number, { order: number; id: number }>()
  state.groups.forEach((g, idx) => {
    rankMap.set(g.id, { order: typeof g.order === 'number' ? g.order : idx, id: g.id })
  })
  return items.slice().sort((a, b) => {
    const hasA = a.group_id !== null && a.group_id !== undefined
    const hasB = b.group_id !== null && b.group_id !== undefined
    if (hasA !== hasB) return hasA ? -1 : 1
    if (hasA && hasB && a.group_id !== b.group_id) {
      const ra = rankMap.get(a.group_id as number)
      const rb = rankMap.get(b.group_id as number)
      const oa = ra ? ra.order : Number.MAX_SAFE_INTEGER
      const ob = rb ? rb.order : Number.MAX_SAFE_INTEGER
      if (oa !== ob) return oa - ob
      return (a.group_id as number) - (b.group_id as number)
    }
    const oa = a.stats?.overdue ?? 0
    const ob = b.stats?.overdue ?? 0
    if (ob !== oa) return ob - oa
    const openA = a.stats?.open ?? 0
    const openB = b.stats?.open ?? 0
    if (openB !== openA) return openB - openA
    return a.id - b.id
  })
}

export function setActiveEntityContext(ctx: {
  project?: { id: number; name: string } | null
  meeting?: { id: number; title: string } | null
}) {
  if ('project' in ctx) {
    activeEntityContext.project = ctx.project ? { id: ctx.project.id, name: ctx.project.name } : null
  }
  if ('meeting' in ctx) {
    activeEntityContext.meeting = ctx.meeting ? { id: ctx.meeting.id, title: ctx.meeting.title } : null
  }
}

export function clearActiveEntityContext() {
  activeEntityContext.project = null
  activeEntityContext.meeting = null
}

let toastSeq = 1
let initPromise: Promise<void> | null = null
const peopleById = computed(() => new Map(state.people.map((person) => [person.id, person])))
const groupsById = computed(() => new Map(state.groups.map((group) => [group.id, group])))

const sessionChangeKey = `omt:session-change:${appBasePath()}`
let reloading = false
let sessionRevision = 0

function reloadSession() {
  if (reloading) return
  reloading = true
  sessionRevision++
  clearListReads()
  state.user = null
  state.people = []
  state.groups = []
  clearActiveEntityContext()
  // Unmount protected views and their unsaved-draft guards before navigation.
  void nextTick(() => window.location.reload())
}

let channel: BroadcastChannel | null = null
const syncListeners = new Set<(ev: LiveSyncEvent) => void>()

if (typeof window !== 'undefined' && 'BroadcastChannel' in window) {
  try {
    channel = new BroadcastChannel(`omt:live:${appBasePath()}`)
    channel.onmessage = (e) => {
      if (e.data === sessionChangeKey) {
        reloadSession()
      } else if (e.data && typeof e.data === 'object') {
        clearListReads()
        const ev = e.data as LiveSyncEvent
        if (ev.kind === 'catalog') {
          void refreshCatalog()
        }
        syncListeners.forEach((fn) => fn(ev))
      }
    }
  } catch {
    channel = null
  }
}

// Both signals contain only an invalidation. The server supplies the new identity.
window.addEventListener('storage', (event) => {
  if (event.key === sessionChangeKey) reloadSession()
})

function announceSessionChange() {
  sessionRevision++
  clearListReads()
  try {
    channel?.postMessage(sessionChangeKey)
  } catch {
    // A suspended browser context can close its channel.
  }
  try {
    // The value just needs to change for each write, including on ordinary HTTP.
    localStorage.setItem(sessionChangeKey, `${Date.now()}-${Math.random()}`)
  } catch {
    // Storage can be disabled by browser policy.
  }
}

let checkingSession = false
async function checkResumedSession() {
  if (!state.initialized || reloading || checkingSession) return
  checkingSession = true
  const previous = state.user
  try {
    const current = await apiRequest<{ user: Person | null }>('/api/session')
    if (
      state.user === previous &&
      (current.user?.id !== previous?.id ||
        current.user?.role !== previous?.role ||
        current.user?.active !== previous?.active)
    ) {
      reloadSession()
    }
  } catch {
    // A network error does not establish that the signed-in account changed.
  } finally {
    checkingSession = false
  }
}
setForbiddenHandler(() => {
  void checkResumedSession()
})
window.addEventListener('focus', checkResumedSession)
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') void checkResumedSession()
})
window.addEventListener('pageshow', (event) => {
  if (event.persisted) reloadSession()
})

export function effectiveRoleOf(person: Pick<Person, 'id' | 'role'> | null | undefined): SystemRole {
  if (!person) return 'member'
  if (person.role === 'pending') return 'pending'
  if (isReservedAdminAccount(person.id) && person.role === 'admin') return 'admin'
  if (person.role === 'sre') return 'sre'
  return 'member'
}

export function isServiceOrNetworkError(err: unknown): boolean {
  if (err instanceof ApiError) {
    return err.status >= 500 || err.status === 0
  }
  return true
}

export function formatServiceError(err: unknown, fallback = '服务暂不可用或网络连接异常，请稍后重试'): string {
  if (err instanceof ApiError && err.message) {
    return err.message
  }
  return fallback
}

export function emitLiveSync(
  kind: LiveSyncEvent['kind'],
  extra?: { meetingId?: number; projectId?: number }
) {
  const payload: LiveSyncEvent = {
    kind,
    meetingId: extra?.meetingId,
    projectId: extra?.projectId,
    at: Date.now()
  }
  if (channel) {
    try {
      channel.postMessage(payload)
    } catch {
      // ignore
    }
  }
}

export function onLiveSync(listener: (ev: LiveSyncEvent) => void): () => void {
  syncListeners.add(listener)
  return () => {
    syncListeners.delete(listener)
  }
}

const toastTimers = new Map<number, ReturnType<typeof setTimeout>>()

const toastDurations = { success: 3000, info: 4000, error: 5000 }

function removeToast(id: number) {
  clearTimeout(toastTimers.get(id))
  toastTimers.delete(id)
  const index = state.toasts.findIndex(item => item.id === id)
  if (index >= 0) state.toasts.splice(index, 1)
}

export function toast(text: string, type: ToastMessage['type'] = 'info', duration?: number) {
  // Repeated feedback gets a full reading interval without stacking duplicates.
  const existing = state.toasts.find(
    item => item.text === text || (type !== 'error' && item.type === type)
  )
  const id = existing?.id ?? toastSeq++
  if (existing) {
    existing.text = text
    existing.type = type
    clearTimeout(toastTimers.get(id))
  } else {
    if (state.toasts.length >= 2) removeToast(state.toasts[0].id)
    state.toasts.push({ id, text, type })
  }
  const delay = duration && duration > 0 ? duration : toastDurations[type]
  toastTimers.set(id, setTimeout(() => removeToast(id), delay))
}

export function notifyError(err: unknown, fallback = '操作失败') {
  const message = err instanceof Error && err.message ? err.message : fallback
  toast(message, 'error', err instanceof ApiError && err.reference ? 12000 : undefined)
}

let catalogSeq = 0

export async function refreshCatalog() {
  if (!state.user || state.user.role === 'pending') return
  const user = state.user
  const seq = ++catalogSeq
  try {
    const [people, groups] = await Promise.all([api.listPeople(), api.listGroups()])
    if (state.user !== user || seq !== catalogSeq) return
    state.people = Array.isArray(people) ? people : []
    state.groups = Array.isArray(groups) ? groups : []
    const selfRecord = state.people.find((p) => p.id === user.id)
    if (
      selfRecord &&
      (effectiveRoleOf(selfRecord) !== effectiveRoleOf(user) || selfRecord.active !== user.active)
    ) {
      void checkResumedSession()
    }
  } catch {
    // ignore background catalog errors
  }
}

async function applySession(res: {
  user: Person | null
  auth_mode?: AuthMode
  feedback_url?: string
  people?: Person[]
  groups?: Group[]
  projects?: ProjectListItem[]
}) {
  if (res.auth_mode === 'ad' || res.auth_mode === 'local' || res.auth_mode === 'mixed') {
    state.authMode = res.auth_mode
  }
  if (res.user?.id !== state.user?.id || res.user?.role !== state.user?.role) clearListReads()
  state.sessionError = ''
  state.user = res.user
  state.feedbackUrl = res.feedback_url ?? ''
  if (!res.user || res.user.role === 'pending') {
    state.people = []
    state.groups = []
    return
  }
  if (res.projects) seedList(buildApiUrl('/api/projects'), getCookie(csrfCookieName()), res.projects)
  state.people = res.people ?? []
  state.groups = res.groups ?? []
  if (!res.people || !res.groups) await refreshCatalog()
}

export async function bootstrapSession(initialPath: string, force = false): Promise<void> {
  if (state.initialized && !force) return
  if (initPromise) return initPromise
  const revision = sessionRevision

  initPromise = (async () => {
    try {
      const res = await api.getSession(initialPath)
      if (revision !== sessionRevision) return
      if (
        state.user &&
        res.user &&
        (res.user.id !== state.user.id ||
          res.user.role !== state.user.role ||
          res.user.active !== state.user.active)
      ) {
        reloadSession()
        return
      }
      await applySession(res)
    } catch (err) {
      if (revision !== sessionRevision) return
      if (err instanceof ApiError && err.status === 401) {
        state.user = null
        state.people = []
        state.groups = []
        state.sessionError = ''
      } else {
        state.sessionError = formatServiceError(err)
      }
    } finally {
      state.initialized = true
      initPromise = null
    }
  })()

  return initPromise
}

export async function refreshSession(targetPath = '/workbench'): Promise<Person | null> {
  const revision = sessionRevision
  const res = await api.getSession(targetPath)
  if (revision !== sessionRevision) return state.user
  await applySession(res)
  state.initialized = true
  return res.user
}

export function useAppStore() {
  const currentRole = computed<SystemRole>(() => effectiveRoleOf(state.user))
  const isPending = computed(() => state.user?.role === 'pending')
  // Dedicated admin: both id and role are 'admin'
  const isDedicatedAdmin = computed(() => currentRole.value === 'admin')
  const isAdmin = isDedicatedAdmin
  const isSre = computed(() => currentRole.value === 'sre')
  // Matches backend manager(): dedicated admin or sre
  const isManager = computed(() => currentRole.value === 'admin' || currentRole.value === 'sre')
  const canManage = isManager
  const canManageGroups = isManager
  const canAccessSettings = isManager
  const canAccessAudit = isManager
  const canAccessPush = isManager
  const canCreateProject = isManager
  const canReviseMinutes = isManager
  const canAssignSreRole = isDedicatedAdmin
  // All activated users can create meetings
  const canCreateMeeting = computed(() => Boolean(state.user && state.user.role !== 'pending'))

  const businessPeople = computed(() => state.people.filter((p) => p.role !== 'pending'))
  const activePeople = computed(() =>
    state.people.filter((p) => p.active && p.role !== 'pending')
  )
  const pendingPeople = computed(() => state.people.filter((p) => p.role === 'pending'))

  // Picker filtering (Item 8): hide reserved admin account from non-admin pickers while keeping read-only name lookup intact
  function isPickerHiddenPerson(personOrId: Person | string | null | undefined): boolean {
    if (!personOrId) return false
    if (isDedicatedAdmin.value) return false
    const id = typeof personOrId === 'string' ? personOrId : personOrId.id
    return isReservedAdminAccount(id)
  }

  const selectableBusinessPeople = computed(() =>
    businessPeople.value.filter((p) => !isPickerHiddenPerson(p))
  )
  const selectableActivePeople = computed(() =>
    activePeople.value.filter((p) => !isPickerHiddenPerson(p))
  )

  function filterSelectableMemberIds(ids: string[]): string[] {
    return (ids || []).filter((id) => !isPickerHiddenPerson(id))
  }
  const activeGroups = computed(() =>
    state.groups
      .filter((g) => g.active)
      .slice()
      .sort((a, b) => a.order - b.order || a.id - b.id)
  )

  function personOf(username: string | null | undefined): Person | undefined {
    if (!username) return undefined
    return peopleById.value.get(username)
  }

  function personName(username: string | null | undefined): string {
    if (!username) return '—'
    const found = personOf(username)
    return found?.name || username
  }

  function groupName(groupId: number | null | undefined): string {
    if (groupId === null || groupId === undefined) return '未分组'
    const g = groupsById.value.get(groupId)
    return g ? g.name : '未分组'
  }

  // Matches backend Project.involves(user): reporter or follower
  function involvesProject(
    project: (Pick<Project, 'reporter'> & Partial<Pick<Project, 'followers'>>) | null | undefined
  ): boolean {
    if (!state.user || !project) return false
    return (
      project.reporter === state.user.id ||
      (project.followers || []).includes(state.user.id)
    )
  }

  function isProjectReporter(
    project: Pick<Project, 'reporter'> | null | undefined
  ): boolean {
    if (!state.user || !project) return false
    return project.reporter === state.user.id
  }

  function isArchivedProject(
    project: Pick<Project, 'status' | 'archived_at'> | null | undefined
  ): boolean {
    if (!project) return false
    return Boolean(project.archived_at) || project.status === 'completed' || project.status === 'paused'
  }

  // Only dedicated admin can delete or restore deleted projects
  function canDeleteProject(
    _project?: Pick<Project, 'id'> | null
  ): boolean {
    return isDedicatedAdmin.value
  }

  // Item 9 isolation: dedicated admin global; SRE only involved projects (reporter or follower); member only own reported projects
  function canManageProject(
    project: (Pick<Project, 'reporter'> & Partial<Pick<Project, 'followers'>>) | null | undefined
  ): boolean {
    if (!state.user || !project) return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value) return involvesProject(project)
    return isProjectReporter(project)
  }

  const canEditProjectMeta = canManageProject
  const canManageMilestones = canManageProject

  function canManageProjectSummary(
    project: (Pick<Project, 'reporter'> & Partial<Pick<Project, 'followers' | 'group_kind'>>) | null | undefined
  ): boolean {
    if (!state.user || !project) return false
    return isDedicatedAdmin.value || (isSre.value && involvesProject(project))
      || (project.group_kind === 'events' && isProjectReporter(project))
  }

  // Matches backend meetings.py can_host(): SRE/dedicated admin or meeting host (draft edit, agenda, lock, start, present, end)
  function canControlMeeting(
    meeting: Pick<Meeting, 'host'> | null | undefined
  ): boolean {
    if (!state.user || !meeting) return false
    return isManager.value || meeting.host === state.user.id
  }

  // Matches backend meetings.py can_void(): SRE/dedicated admin all; normal creator only own draft meetings
  function canVoidMeeting(
    meeting: Pick<Meeting, 'host' | 'status'> | null | undefined
  ): boolean {
    if (!state.user || !meeting) return false
    if (isManager.value) return true
    return meeting.host === state.user.id && meeting.status === 'draft'
  }

  function canDeleteMeeting(meeting: Pick<Meeting, 'host'>) {
    return Boolean(state.user && (isDedicatedAdmin.value || meeting.host === state.user.id))
  }

  const canRestoreMeeting = canVoidMeeting

  // Temporary live-host authority: ONLY when meeting.status === 'live' && host === self (and project in agenda if given)
  function isLiveHostOfMeeting(
    meeting: Pick<Meeting, 'host' | 'status' | 'projects' | 'voided_at'> | null | undefined,
    projectId?: number
  ): boolean {
    if (!state.user || !meeting) return false
    if (meeting.status !== 'live' || meeting.voided_at || meeting.host !== state.user.id) return false
    if (projectId === undefined) return true
    return (meeting.projects || []).some((p) => p.id === projectId)
  }

  function canCreateMilestone(
    project: Pick<Project, 'id' | 'reporter' | 'followers' | 'group_kind'> | null | undefined,
    meeting?: Pick<Meeting, 'host' | 'status' | 'projects'> | null
  ): boolean {
    if (!project || project.group_kind === 'events' || meeting?.status === 'ended') return false
    return canManageProject(project) || isLiveHostOfMeeting(meeting, project.id)
  }

  // Matches backend meetings.py report op: dedicated admin, involved SRE, project reporter, or live meeting host on agenda project
  function canEditMeetingReport(
    meeting: Pick<Meeting, 'host' | 'status' | 'projects'> | null | undefined,
    project: (Pick<Project, 'id' | 'reporter'> & Partial<Pick<Project, 'followers'>>) | null | undefined
  ): boolean {
    if (!state.user || !meeting || !project || meeting.status === 'ended') return false
    if (canManageProject(project)) return true
    return isLiveHostOfMeeting(meeting, project.id)
  }

  // Daily ownership only. Retry, linked updates and deletion must keep using this check.
  function canManageTodoJira(
    todo: Pick<Todo, 'assignee' | 'jira_key' | 'jira_assignee_account' | 'jira_gateway'> | null | undefined,
    project: Pick<Project, 'reporter' | 'followers'> | null | undefined
  ): boolean {
    if (!state.user || !todo || !project) return false
    if (isManager.value) {
      return involvesProject(project)
    }
    if (!todo.jira_key) {
      return todo.assignee === state.user.id
    }
    const remoteAccount = (todo.jira_assignee_account || '').trim()
    const account = todo.jira_gateway ? state.user.jira_account : state.user.jira_sdk_account
    const myJiraAccount = (account ?? state.user.id).trim()
    return Boolean(
      remoteAccount &&
        myJiraAccount &&
        remoteAccount.toLowerCase() === myJiraAccount.toLowerCase()
    )
  }

  function canCreateTodoJira(
    todo: Pick<Todo, 'assignee'> & Partial<Pick<Todo, 'project_id' | 'jira_key' | 'sync_state'>>,
    project: Pick<Project, 'id' | 'reporter' | 'followers' | 'group_kind'> | null | undefined,
    meeting?: Meeting | null
  ): boolean {
    if (!project || (todo.project_id !== undefined && todo.project_id !== project.id)) return false
    if (todo.jira_key || (todo.sync_state && todo.sync_state !== 'unlinked')) return false
    return canManageTodoJira({ assignee: todo.assignee, jira_key: null }, project) ||
      (project.group_kind !== 'events' && isLiveHostOfMeeting(meeting, project.id))
  }

  // Matches backend projects.py todos POST: dedicated admin, involved SRE, live host (agenda project), or project follower (creating own todo)
  function canCreateTodoInProject(
    project: (Pick<Project, 'id' | 'reporter' | 'followers'> & Partial<Pick<Project, 'group_kind'>>) | null | undefined,
    liveMeeting?: Pick<Meeting, 'host' | 'status' | 'projects'> | null
  ): boolean {
    if (!state.user || !project || project.group_kind === 'events') return false
    if (liveMeeting?.status === 'ended') return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value && involvesProject(project)) return true
    if (liveMeeting && isLiveHostOfMeeting(liveMeeting, project.id)) return true
    return (project.followers || []).includes(state.user.id)
  }

  // Whether creating a todo allows choosing any project follower (dedicated admin, involved SRE, or live host); normal follower can only assign to self on creation
  function canAssignOthersOnTodoCreate(
    project: (Pick<Project, 'id'> & Partial<Pick<Project, 'reporter' | 'followers'>>) | null | undefined,
    liveMeeting?: Pick<Meeting, 'host' | 'status' | 'projects'> | null
  ): boolean {
    if (!state.user || !project) return false
    if (liveMeeting?.status === 'ended') return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value && project.reporter !== undefined && involvesProject(project as Pick<Project, 'reporter' | 'followers'>)) {
      return true
    }
    return Boolean(liveMeeting && isLiveHostOfMeeting(liveMeeting, project.id))
  }

  // Matches backend projects.py todos PATCH: dedicated admin, involved SRE, live host (local todos), or follower editing own todo
  function canEditTodoInProject(
    todo: Pick<Todo, 'assignee' | 'jira_key' | 'sync_state'> | null | undefined,
    project: Pick<Project, 'id' | 'reporter' | 'followers'> | null | undefined,
    liveMeeting?: Pick<Meeting, 'host' | 'status' | 'projects'> | null
  ): boolean {
    if (!state.user || !todo || !project) return false
    if (liveMeeting?.status === 'ended') return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value && involvesProject(project)) return true
    const isOwnFollowerTask =
      (project.followers || []).includes(state.user.id) && todo.assignee === state.user.id
    if (isOwnFollowerTask) return true
    return Boolean(liveMeeting && isLiveHostOfMeeting(liveMeeting, project.id))
  }

  // Matches backend projects.py todos DELETE: live host NEVER grants delete; SRE isolated to involved projects; linked todos require Jira ownership
  function canDeleteTodoInProject(
    todo: Todo | null | undefined,
    project: Pick<Project, 'id' | 'reporter' | 'followers'> | null | undefined,
    liveMeeting?: Pick<Meeting, 'status'> | null
  ): boolean {
    if (!state.user || !todo || !project) return false
    if (liveMeeting?.status === 'ended') return false
    const baseAllowed =
      isDedicatedAdmin.value ||
      (isSre.value && involvesProject(project)) ||
      ((project.followers || []).includes(state.user.id) && todo.assignee === state.user.id)
    if (!baseAllowed) return false
    if (!canDeleteJiraTodo(todo)) return false
    if (todo.sync_state && todo.sync_state !== 'unlinked') {
      return canManageTodoJira(todo, project)
    }
    return true
  }

  // Matches backend projects.py todos complete/reopen: dedicated admin, involved SRE, live host (local todos), or follower completing own todo
  function canCompleteTodoInProject(
    todo: Pick<Todo, 'assignee' | 'project_id' | 'jira_key' | 'sync_state'> | null | undefined,
    project?: Pick<Project, 'id' | 'reporter' | 'followers'> | null,
    liveMeeting?: Pick<Meeting, 'host' | 'status' | 'projects'> | null
  ): boolean {
    if (!state.user || !todo) return false
    if (liveMeeting?.status === 'ended') return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value && project && involvesProject(project)) return true
    const pid = project?.id ?? todo.project_id
    if (liveMeeting && isLiveHostOfMeeting(liveMeeting, pid)) {
      return true
    }
    if (todo.assignee !== state.user.id) return false
    if (project) {
      return (project.followers || []).includes(state.user.id)
    }
    return true
  }

  // Matches backend events.py: dedicated admin global; SRE and member only in participated projects
  function canCreateEvent(
    project: Pick<Project, 'reporter' | 'followers'> | null | undefined
  ): boolean {
    if (!state.user || !project || isPending.value) return false
    return isDedicatedAdmin.value || involvesProject(project)
  }

  // Matches backend events.py: manual events editable by dedicated admin, involved SRE, or recorder in participated project; collected events use canEditCollectedEventOccurredAt
  function canEditEvent(
    record: (Pick<ProjectEvent, 'recorder'> & Partial<Pick<ProjectEvent, 'source'>>) | null | undefined,
    project?: Pick<Project, 'reporter' | 'followers'> | null
  ): boolean {
    if (!state.user || !record || isPending.value) return false
    if (record.source === 'collected') return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value) {
      return project ? involvesProject(project) : record.recorder === state.user.id
    }
    if (project && !involvesProject(project)) return false
    return record.recorder === state.user.id
  }

  // Collected events allow patching missing occurred_at ONLY by dedicated admin or involved SRE (normal members cannot patch collected events)
  function canEditCollectedEventOccurredAt(
    project: Pick<Project, 'reporter' | 'followers'> | null | undefined
  ): boolean {
    if (!state.user || !project) return false
    return isDedicatedAdmin.value || (isSre.value && involvesProject(project))
  }

  // Matches backend accounts.py: reserved admin immutable; dedicated admin manages sre/member/pending; sre only pending/member
  function canEditPerson(target: Pick<Person, 'id' | 'role'> | null | undefined): boolean {
    if (!state.user || !target || isReservedAdminAccount(target.id)) return false
    if (isDedicatedAdmin.value) return true
    if (isSre.value) {
      const targetRole = effectiveRoleOf(target)
      return targetRole === 'pending' || targetRole === 'member'
    }
    return false
  }

  async function login(username: string, password: string, initialPath?: string) {
    const res = await api.login(username, password, initialPath)
    announceSessionChange()
    await applySession(res)
    state.initialized = true
    return res.user
  }

  async function logout() {
    try {
      await api.logout()
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) throw err
    }
    announceSessionChange()
    state.user = null
    state.people = []
    state.groups = []
    state.sessionError = ''
    clearActiveEntityContext()
  }

  return {
    state,
    activeEntityContext,
    setActiveEntityContext,
    clearActiveEntityContext,
    currentRole,
    isPending,
    isDedicatedAdmin,
    isAdmin,
    isSre,
    isManager,
    canManage,
    canManageGroups,
    canAccessSettings,
    canAccessAudit,
    canAccessPush,
    canCreateProject,
    canCreateMeeting,
    canReviseMinutes,
    canAssignSreRole,
    businessPeople,
    activePeople,
    pendingPeople,
    isPickerHiddenPerson,
    selectableBusinessPeople,
    selectableActivePeople,
    filterSelectableMemberIds,
    activeGroups,
    personOf,
    personName,
    groupName,
    involvesProject,
    isProjectReporter,
    isArchivedProject,
    canDeleteProject,
    canEditProjectMeta,
    canManageProject,
    canManageMilestones,
    canCreateMilestone,
    canManageProjectSummary,
    canControlMeeting,
    canVoidMeeting,
    canDeleteMeeting,
    canRestoreMeeting,
    isLiveHostOfMeeting,
    canEditMeetingReport,
    canManageTodoJira,
    canCreateTodoJira,
    canCreateTodoInProject,
    canAssignOthersOnTodoCreate,
    canEditTodoInProject,
    canDeleteTodoInProject,
    canCompleteTodoInProject,
    canCreateEvent,
    canEditEvent,
    canEditCollectedEventOccurredAt,
    canEditPerson,
    bootstrapSession,
    refreshSession,
    refreshCatalog,
    login,
    logout,
    toast,
    notifyError,
    emitLiveSync,
    onLiveSync,
    assistantRequest,
    requestProjectSummary,
    sortProjectsByGroup
  }
}
