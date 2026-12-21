// Only the four unfiltered lists shared by the main pages use this session-memory cache.
import { appBasePath } from '@/utils/basePath'

export type ListRead = 'fresh' | 'navigation'
type Entry = { until: number; response: Promise<unknown> }

const lists = new Map<string, Entry>()
const maxAgeMs = 10_000
let sessionToken = ''

// Both the login seed and list responses come from JSON. Even a shared pending
// request must give each page its own editable copy on older browsers.
function copyList<T>(data: T): T {
  return typeof structuredClone === 'function' ? structuredClone(data) : JSON.parse(JSON.stringify(data))
}

export function clearListReads() {
  lists.clear()
}

function useSession(token: string) {
  const scopedToken = `${appBasePath()}|${token}`
  if (scopedToken !== sessionToken) {
    clearListReads()
    sessionToken = scopedToken
  }
}

export function seedList<T>(path: string, token: string, data: T) {
  useSession(token)
  lists.set(path, { until: Date.now() + maxAgeMs, response: Promise.resolve(data) })
}

export function readList<T>(path: string, mode: ListRead, token: string, fetchList: () => Promise<T>): Promise<T> {
  useSession(token)
  const current = lists.get(path)
  if (current && (current.until === Infinity || (mode === 'navigation' && current.until > Date.now()))) {
    return current.response.then(data => copyList(data as T))
  }
  const entry: Entry = { until: Infinity, response: fetchList() }
  lists.set(path, entry)
  return (entry.response as Promise<T>).then(data => {
    entry.until = Date.now() + maxAgeMs
    return copyList(data)
  }, error => {
    if (lists.get(path) === entry) lists.delete(path)
    throw error
  })
}
