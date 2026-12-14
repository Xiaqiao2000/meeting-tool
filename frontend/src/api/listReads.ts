// Only the four unfiltered lists shared by the main pages use this session-memory cache.
import { appBasePath } from '@/utils/basePath'

export type ListRead = 'fresh' | 'navigation'
type Entry = { until: number; response: Promise<unknown> }

const lists = new Map<string, Entry>()
const maxAgeMs = 10_000
let sessionToken = ''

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
    return current.response.then(data => structuredClone(data as T))
  }
  const entry: Entry = { until: Infinity, response: fetchList() }
  lists.set(path, entry)
  return (entry.response as Promise<T>).then(data => {
    entry.until = Date.now() + maxAgeMs
    return structuredClone(data)
  }, error => {
    if (lists.get(path) === entry) lists.delete(path)
    throw error
  })
}
