import { computed, reactive, ref, watch, type ComputedRef, type Ref } from 'vue'

export interface IndexedItem<T> {
  item: T
  index: number
}

export interface ClientPaginationResult<T> {
  page: Ref<number>
  pageSize: Ref<number>
  total: ComputedRef<number>
  totalPages: ComputedRef<number>
  offset: ComputedRef<number>
  items: ComputedRef<T[]>
  indexedItems: ComputedRef<IndexedItem<T>[]>
  resetPage: () => void
  goToIndex: (realIndex: number) => void
}

/**
 * Reusable client-side pagination with automatic page clamping on delete/filter/refresh
 * and real 0-based index preservation (`offset` and `indexedItems`).
 */
export function useClientPagination<T>(
  source: Ref<readonly T[]> | ComputedRef<readonly T[]>,
  initialPageSize = 10
): ClientPaginationResult<T> {
  const page = ref(1)
  const pageSize = ref(Math.max(1, initialPageSize))

  const total = computed(() => source.value.length)
  const totalPages = computed(() => Math.max(1, Math.ceil(total.value / Math.max(1, pageSize.value))))

  watch([totalPages, pageSize], () => {
    if (page.value > totalPages.value) {
      page.value = totalPages.value
    } else if (page.value < 1) {
      page.value = 1
    }
  })

  const clampedPage = computed(() => Math.min(Math.max(1, page.value), totalPages.value))
  const offset = computed(() => (clampedPage.value - 1) * Math.max(1, pageSize.value))

  const items = computed<T[]>(() => {
    const start = offset.value
    return source.value.slice(start, start + Math.max(1, pageSize.value))
  })

  const indexedItems = computed<IndexedItem<T>[]>(() => {
    const start = offset.value
    const slice = items.value
    return slice.map((item, idx) => ({ item, index: start + idx }))
  })

  function resetPage() {
    page.value = 1
  }

  function goToIndex(realIndex: number) {
    if (realIndex < 0) {
      page.value = 1
      return
    }
    const target = Math.floor(realIndex / Math.max(1, pageSize.value)) + 1
    page.value = Math.min(Math.max(1, target), totalPages.value)
  }

  return {
    page,
    pageSize,
    total,
    totalPages,
    offset,
    items,
    indexedItems,
    resetPage,
    goToIndex
  }
}

/**
 * Helper for independent pagination across dynamically keyed expandable cards/groups
 * (e.g., per-milestone todo lists, per-project expanded lists).
 * Clamps page on every read so deletions/refreshes never land on an empty page.
 */
export function useKeyedPagination(defaultPageSize = 10) {
  const pages = reactive<Record<string, number>>({})
  const size = Math.max(1, defaultPageSize)

  function getPage(key: string | number, totalItems: number, pageSize = size): number {
    const k = String(key)
    const maxPage = Math.max(1, Math.ceil(totalItems / Math.max(1, pageSize)))
    const cur = pages[k] ?? 1
    const clamped = Math.min(Math.max(1, cur), maxPage)
    if (cur !== clamped) {
      pages[k] = clamped
    }
    return clamped
  }

  function setPage(key: string | number, nextPage: number, totalItems?: number, pageSize = size) {
    const k = String(key)
    const maxPage =
      totalItems !== undefined ? Math.max(1, Math.ceil(totalItems / Math.max(1, pageSize))) : Infinity
    pages[k] = Math.min(Math.max(1, Math.floor(nextPage) || 1), maxPage)
  }

  function slice<T>(key: string | number, list: readonly T[], pageSize = size): T[] {
    const ps = Math.max(1, pageSize)
    const p = getPage(key, list.length, ps)
    const start = (p - 1) * ps
    return list.slice(start, start + ps)
  }

  function sliceIndexed<T>(key: string | number, list: readonly T[], pageSize = size): IndexedItem<T>[] {
    const ps = Math.max(1, pageSize)
    const p = getPage(key, list.length, ps)
    const start = (p - 1) * ps
    return list.slice(start, start + ps).map((item, idx) => ({ item, index: start + idx }))
  }

  function reset(key?: string | number) {
    if (key === undefined) {
      for (const k of Object.keys(pages)) delete pages[k]
    } else {
      pages[String(key)] = 1
    }
  }

  return {
    pages,
    getPage,
    setPage,
    slice,
    sliceIndexed,
    reset
  }
}
