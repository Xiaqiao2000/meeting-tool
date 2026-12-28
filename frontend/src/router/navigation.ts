import { api } from '@/api/client'
import type { MeetingViewMode } from '@/api/types'
import { withAppBase } from '@/utils/basePath'

const ALLOWED_POST_LOGIN_RE = /^(\/$|\/(workbench|work-summaries|quarterly|knowledge|projects|sprints|archives|todos|meetings|screen|audit|settings|push|models)(\/|$))/
const ALLOWED_RETURN_RE = /^\/(meetings|screen|projects|sprints|archives|todos|workbench|work-summaries|quarterly|knowledge)(\/|$)/
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/

function firstString(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

function parseSameOriginAppUrl(raw: unknown): { pathname: string; search: string; hash: string } | null {
  const rawStr = firstString(raw)
  if (!rawStr || CONTROL_CHAR_RE.test(rawStr)) return null
  const val = rawStr.trim()
  if (!val || !val.startsWith('/') || val.startsWith('//') || val.includes('\\')) {
    return null
  }
  try {
    const base =
      typeof window !== 'undefined' && window.location?.origin && window.location.origin !== 'null'
        ? window.location.origin
        : 'http://localhost'
    const target = new URL(val, base)
    if (target.origin !== base) return null
    if (!target.pathname.startsWith('/') || target.pathname.startsWith('//')) return null
    return { pathname: target.pathname, search: target.search, hash: target.hash }
  } catch {
    return null
  }
}

export function postLoginPath(redirect: unknown): string {
  const target = parseSameOriginAppUrl(redirect)
  if (target && !/^\/login\/?$/i.test(target.pathname) && ALLOWED_POST_LOGIN_RE.test(target.pathname)) {
    return target.pathname + target.search + target.hash
  }
  return '/workbench'
}

export function parseSafeReturnPath(raw: unknown): string | null {
  const target = parseSameOriginAppUrl(raw)
  if (!target) return null
  if (!ALLOWED_RETURN_RE.test(target.pathname)) return null
  return target.pathname + target.search + target.hash
}

export function normalizeMeetingView(raw: unknown): MeetingViewMode {
  const val = firstString(raw)
  if (val === 'reporter' || val === 'audience') return 'reporter'
  if (val === 'overview' || val === 'leader') return 'overview'
  return 'preview'
}

export function parsePositiveIntQuery(raw: unknown): number | null {
  const val = firstString(raw).trim()
  if (!/^[1-9]\d*$/.test(val)) return null
  const num = Number(val)
  return Number.isSafeInteger(num) ? num : null
}

export function extractMeetingIdFromPath(path: string | null | undefined): number | null {
  const safe = parseSafeReturnPath(path)
  if (!safe) return null
  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost'
    const url = new URL(safe, base)
    const m = /^\/meetings\/([1-9]\d*)(?:\/|$)/.exec(url.pathname)
    if (m) return Number(m[1])
    if (url.pathname === '/screen') {
      const mid = parsePositiveIntQuery(url.searchParams.get('mid'))
      if (mid) return mid
      const back = parseSafeReturnPath(url.searchParams.get('back'))
      if (back) return extractMeetingIdFromPath(back)
    }
  } catch {
    // ignore malformed path
  }
  return null
}

export function returnLabelForPath(path: string | null | undefined): string {
  const safe = parseSafeReturnPath(path)
  if (!safe) return '项目管理'
  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost'
    const url = new URL(safe, base)
    if (/^\/meetings\/[1-9]\d*$/.test(url.pathname)) {
      const view = normalizeMeetingView(url.searchParams.get('view'))
      if (view === 'reporter') return '返回项目汇报'
      if (view === 'overview') return '返回整体概览'
      return '返回会议内容预览'
    }
    if (url.pathname.startsWith('/meetings')) return '返回会议中心'
    if (url.pathname === '/screen') {
      const mode = url.searchParams.get('mode')
      if (mode === 'report') return '返回 OPS 投屏（汇报）'
      if (mode === 'overview') return '返回 OPS 投屏（总览）'
      return '返回 OPS 投屏'
    }
    if (url.pathname.startsWith('/archives')) return '返回归档管理'
    if (url.pathname.startsWith('/sprints')) return '返回项目冲刺'
    if (url.pathname.startsWith('/knowledge')) return '返回经验知识库'
    if (url.pathname.startsWith('/todos')) return '返回待办列表'
    if (url.pathname.startsWith('/work-summaries')) return '返回工作总结'
    if (url.pathname.startsWith('/quarterly')) return '返回工作总结'
    if (url.pathname.startsWith('/workbench')) return '返回工作台'
  } catch {
    // fallback
  }
  return '项目管理'
}

export function buildProjectDetailLocation(
  projectId: number,
  options?: {
    from?: string | null
    mid?: number | null
    ms?: number | null
    event?: number | null
    noteId?: number | null
    tab?: string | null
  }
): { path: string; query: Record<string, string> } {
  const query: Record<string, string> = {}
  const safeFrom = parseSafeReturnPath(options?.from)
  if (safeFrom) query.from = safeFrom
  if (options?.mid && options.mid > 0) query.mid = String(options.mid)
  if (options?.ms && options.ms > 0) query.ms = String(options.ms)
  if (options?.event && options.event > 0) query.event = String(options.event)
  if (options?.noteId && options.noteId > 0) query.noteId = String(options.noteId)
  if (options?.tab) {
    query.tab = options.tab === 'notes' ? 'board' : options.tab
  }
  return { path: `/projects/${projectId}`, query }
}

export function buildProjectDetailHref(
  projectId: number,
  options?: { from?: string | null; mid?: number | null }
): string {
  const loc = buildProjectDetailLocation(projectId, options)
  const sp = new URLSearchParams(loc.query)
  const qs = sp.toString()
  const appPath = qs ? `${loc.path}?${qs}` : loc.path
  return withAppBase(appPath)
}

export function restoredPageSize(raw: unknown, choices: readonly number[]): number {
  const value = parsePositiveIntQuery(raw)
  return value && choices.includes(value) ? value : choices[0]
}

export function buildMeetingPath(
  meetingId: number,
  options?: { view?: MeetingViewMode; p?: number | null; pg?: number | null; list?: Record<string, string | number | undefined> }
): string {
  const sp = new URLSearchParams()
  for (const [key, value] of Object.entries(options?.list || {})) {
    if (value !== undefined && value !== '') sp.set(key, String(value))
  }
  if (options?.view) sp.set('view', options.view)
  if (options?.p && options.p > 0) sp.set('p', String(options.p))
  if (options?.pg && options.pg > 1) sp.set('pg', String(options.pg))
  const qs = sp.toString()
  return qs ? `/meetings/${meetingId}?${qs}` : `/meetings/${meetingId}`
}

// Start shared reads while Vue Router loads the requested page's code.
// Mutations, polling and the audit query always use their regular live requests.
export function warmPageLists(path: string, meetingScreen = false) {
  const reads: Promise<unknown>[] = []
  const overview = path === '/screen' && !meetingScreen
  if (['/projects', '/archives', '/workbench', '/todos'].includes(path) || overview) {
    reads.push(api.listProjects('navigation'))
  }
  // Workbench and Todos read scoped work-items. A global todo preload there
  // would bypass the active date filter and fetch the whole catalog unused.
  if (overview) {
    reads.push(api.listTodos(undefined, 'navigation'))
  }
  if (['/workbench', '/screen'].includes(path)) {
    reads.push(api.listMeetings('navigation'))
  }
  if (path === '/todos' || overview) {
    reads.push(api.listMilestones(undefined, 'navigation'))
  }
  void Promise.allSettled(reads)
}
