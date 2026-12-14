const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/

function currentOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin && window.location.origin !== 'null') {
    return window.location.origin
  }
  return 'http://localhost'
}

export function appBasePath(): string {
  if (typeof document === 'undefined') return '/'
  const raw = document.querySelector('base[href]')?.getAttribute('href')
  if (!raw || CONTROL_CHAR_RE.test(raw)) return '/'
  const trimmed = raw.trim()
  if (!trimmed || trimmed.startsWith('//') || trimmed.includes('\\')) return '/'

  const origin = currentOrigin()
  try {
    const parsed = new URL(trimmed, origin)
    if (parsed.origin !== origin) return '/'
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '/'
    const collapsed = parsed.pathname.replace(/\/{2,}/g, '/')
    if (!collapsed || collapsed === '/') return '/'
    const withLeading = collapsed.startsWith('/') ? collapsed : `/${collapsed}`
    return withLeading.endsWith('/') ? withLeading : `${withLeading}/`
  } catch {
    return '/'
  }
}

export function appBasePrefix(): string {
  const base = appBasePath()
  return base === '/' ? '' : base.slice(0, -1)
}

export function isNonRootMount(): boolean {
  return appBasePath() !== '/'
}

export function csrfCookieName(): string {
  return isNonRootMount() ? 'omt_csrftoken' : 'csrftoken'
}

export function stripAppBase(pathname: string): string {
  const prefix = appBasePrefix()
  if (!prefix) return pathname
  if (pathname === prefix) return '/'
  if (pathname.startsWith(`${prefix}/`)) {
    return pathname.slice(prefix.length) || '/'
  }
  return pathname
}

export function withAppBase(appPath: string): string {
  if (typeof appPath !== 'string' || CONTROL_CHAR_RE.test(appPath)) return ''
  const trimmed = appPath.trim()
  if (!trimmed || !trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.includes('\\')) {
    return ''
  }

  const origin = currentOrigin()
  try {
    const parsed = new URL(trimmed, origin)
    if (parsed.origin !== origin) return ''
    if (!parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) return ''
    const prefix = appBasePrefix()
    return `${prefix}${parsed.pathname}${parsed.search}${parsed.hash}`
  } catch {
    return ''
  }
}

export function toAbsoluteAppUrl(appPath: string): string {
  const prefixed = withAppBase(appPath)
  if (!prefixed) return ''
  const origin = currentOrigin()
  try {
    const url = new URL(prefixed, origin)
    if (url.origin !== origin) return ''
    return url.href
  } catch {
    return ''
  }
}
