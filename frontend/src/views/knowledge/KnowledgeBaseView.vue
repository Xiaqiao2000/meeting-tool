<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter, type LocationQueryRaw } from 'vue-router'
import AiMark from '@/components/AiMark.vue'
import NoteExtractionModal from '@/components/NoteExtractionModal.vue'
import KnowledgeInline from './KnowledgeInline.vue'
import PersonalDrafts from '@/components/PersonalDrafts.vue'
import { bringToProjectBoard, canPublishNote, type DraftFormLink, type DraftText } from '@/utils/personalDrafts'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationPlanType,
  ProjectListItem,
  ProjectNote,
  ProjectNoteAttachment,
  ProjectNoteCategory,
  ProjectNoteHistoryEntry
} from '@/api/types'
import {
  buildProjectDetailLocation,
  parsePositiveIntQuery,
  restoredPageSize
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'

const SEARCH_MAX_LEN = 200
const TAG_MAX_LEN = 24
const PAGE_SIZES = [20, 10, 50] as const
const DEFAULT_PAGE_SIZE = 20
interface CategoryOption {
  value: ProjectNoteCategory
  label: string
  tagClass: string
}

const CATEGORY_OPTIONS: CategoryOption[] = [
  { value: 'architecture', label: '架构与链路', tagClass: 'tag-processing' },
  { value: 'release', label: '发布与变更', tagClass: 'tag-warning' },
  { value: 'troubleshooting', label: '排障经验', tagClass: 'tag-error' },
  { value: 'onboarding', label: '交接必读', tagClass: 'tag-success' },
  { value: 'other', label: '其他', tagClass: 'tag-default' }
]

const VALID_CATEGORIES = new Set<string>(CATEGORY_OPTIONS.map((c) => c.value))
const CATEGORY_MAP = new Map<ProjectNoteCategory, CategoryOption>(
  CATEGORY_OPTIONS.map((item) => [item.value, item])
)

function categoryMeta(cat: string): CategoryOption {
  return CATEGORY_MAP.get(cat as ProjectNoteCategory) || CATEGORY_OPTIONS[4]!
}

function planLabel(plan: EventRemediationPlanType | string | undefined): string {
  return plan === 'long' ? '长期整改' : '短期整改'
}

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function noteAttachments(note: ProjectNote | null | undefined): ProjectNoteAttachment[] {
  return Array.isArray(note?.attachments) ? note.attachments : []
}

function noteImages(note: ProjectNote | null | undefined): ProjectNoteAttachment[] {
  return noteAttachments(note).filter((a) => a.is_image)
}

function noteFiles(note: ProjectNote | null | undefined): ProjectNoteAttachment[] {
  return noteAttachments(note).filter((a) => !a.is_image)
}

function noteTags(note: ProjectNote | null | undefined): string[] {
  return Array.isArray(note?.tags) ? note.tags : []
}

function noteEvents(
  note: ProjectNote | null | undefined
): Array<{ id: number; title: string; occurred_at?: string | null }> {
  return Array.isArray(note?.events) ? note.events : []
}

function formatEventTime(raw: string | null | undefined): string {
  if (!raw) return ''
  const trimmed = raw.trim()
  if (!trimmed) return ''
  if (trimmed.length <= 10) return trimmed
  return formatDateTime(trimmed).slice(0, 16)
}

function noteRemediations(
  note: ProjectNote | null | undefined
): Array<{ id: number; title: string; event_id: number; plan: EventRemediationPlanType }> {
  return Array.isArray(note?.remediations) ? note.remediations : []
}

function noteJiraKeys(note: ProjectNote | null | undefined): string[] {
  return Array.isArray(note?.jira_keys) ? note.jira_keys : []
}

// Safe Markdown parser (zero v-html, 100% XSS-safe)
type MdInline =
  | { type: 'text'; text: string }
  | { type: 'code'; text: string }
  | { type: 'strong'; text: string }

type MdBlock =
  | { type: 'heading'; level: number; tokens: MdInline[] }
  | { type: 'code'; lang: string; code: string }
  | { type: 'ul'; items: MdInline[][] }
  | { type: 'ol'; items: MdInline[][] }
  | { type: 'blockquote'; lines: MdInline[][] }
  | { type: 'paragraph'; lines: MdInline[][] }

function parseInlineMarkdown(line: string): MdInline[] {
  const tokens: MdInline[] = []
  const pattern = /(`[^`]+`|\*\*[^*]+\*\*)/g
  let lastIdx = 0
  let match: RegExpExecArray | null
  while ((match = pattern.exec(line)) !== null) {
    if (match.index > lastIdx) {
      tokens.push({ type: 'text', text: line.slice(lastIdx, match.index) })
    }
    const raw = match[0]
    if (raw.startsWith('`') && raw.endsWith('`') && raw.length >= 2) {
      tokens.push({ type: 'code', text: raw.slice(1, -1) })
    } else if (raw.startsWith('**') && raw.endsWith('**') && raw.length >= 4) {
      tokens.push({ type: 'strong', text: raw.slice(2, -2) })
    } else {
      tokens.push({ type: 'text', text: raw })
    }
    lastIdx = match.index + raw.length
  }
  if (lastIdx < line.length) {
    tokens.push({ type: 'text', text: line.slice(lastIdx) })
  }
  return tokens.length ? tokens : [{ type: 'text', text: '' }]
}

function parseMarkdownBlocks(raw: string): MdBlock[] {
  const lines = (raw || '').replace(/\r\n?/g, '\n').split('\n')
  const blocks: MdBlock[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i] ?? ''
    if (!line.trim()) {
      i += 1
      continue
    }

    const fenceMatch = line.match(/^```([\w-]*)\s*$/)
    if (fenceMatch) {
      const lang = fenceMatch[1] || ''
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !/^```\s*$/.test(lines[i] ?? '')) {
        codeLines.push(lines[i] ?? '')
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') })
      continue
    }

    const headingMatch = line.match(/^(#{1,4})\s+(.+)$/)
    if (headingMatch) {
      const level = Math.min(headingMatch[1]!.length + 1, 5)
      blocks.push({
        type: 'heading',
        level,
        tokens: parseInlineMarkdown(headingMatch[2]!.trim())
      })
      i += 1
      continue
    }

    if (/^>\s?/.test(line)) {
      const quoteLines: MdInline[][] = []
      while (i < lines.length && /^>\s?/.test(lines[i] ?? '')) {
        quoteLines.push(parseInlineMarkdown((lines[i] ?? '').replace(/^>\s?/, '')))
        i += 1
      }
      blocks.push({ type: 'blockquote', lines: quoteLines })
      continue
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items: MdInline[][] = []
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i] ?? '')) {
        items.push(parseInlineMarkdown((lines[i] ?? '').replace(/^\s*[-*+]\s+/, '')))
        i += 1
      }
      blocks.push({ type: 'ul', items })
      continue
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items: MdInline[][] = []
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i] ?? '')) {
        items.push(parseInlineMarkdown((lines[i] ?? '').replace(/^\s*\d+\.\s+/, '')))
        i += 1
      }
      blocks.push({ type: 'ol', items })
      continue
    }

    // Consume unmatched Markdown markers as text before looking for the next block.
    const paraLines: MdInline[][] = [parseInlineMarkdown(line)]
    i += 1
    while (
      i < lines.length &&
      (lines[i] ?? '').trim() !== '' &&
      !/^```/.test(lines[i] ?? '') &&
      !/^#{1,4}\s+/.test(lines[i] ?? '') &&
      !/^>\s?/.test(lines[i] ?? '') &&
      !/^\s*[-*+]\s+/.test(lines[i] ?? '') &&
      !/^\s*\d+\.\s+/.test(lines[i] ?? '')
    ) {
      paraLines.push(parseInlineMarkdown(lines[i] ?? ''))
      i += 1
    }
    blocks.push({ type: 'paragraph', lines: paraLines })
  }

  return blocks
}

function noteExcerpt(content: string): string {
  const cleaned = (content || '')
    .replace(/```[\s\S]*?```/g, (m) => m.replace(/```[^\n]*\n?|```/g, ' ').trim())
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '• ')
    .replace(/^\s*>\s?/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\n{2,}/g, '\n')
    .trim()
  return cleaned || '（暂无正文内容）'
}

const route = useRoute()
const router = useRouter()
const store = useAppStore()
const personal = ref<InstanceType<typeof PersonalDrafts> | null>(null)

// Filter & pagination state
const searchInput = ref('')
const appliedQuery = ref('')
const selectedProjectId = ref<number | null>(null)
const selectedCategory = ref<ProjectNoteCategory | ''>('')
const tagInput = ref('')
const selectedTag = ref('')
const favoriteOnly = ref(false)
const pinnedOnly = ref(false)
const page = ref(1)
const pageSize = ref<number>(DEFAULT_PAGE_SIZE)

// Data state
const projects = ref<ProjectListItem[]>([])
const items = ref<ProjectNote[]>([])
const total = ref(0)
const loading = ref(true)
const filtering = ref(false)
const loadError = ref('')
const expandedIds = ref<Set<number>>(new Set())
const extractNoteId = ref<number | null>(null)
const extractNote = computed(() => items.value.find(note => note.id === extractNoteId.value))
const selectedNoteIds = ref<number[]>([])
const fuseModalOpen = ref(false)
const selectedNotes = computed(() =>
  items.value.filter(note => selectedNoteIds.value.includes(note.id))
)
function toggleNoteSelection(id: number) {
  if (selectedNoteIds.value.includes(id)) {
    selectedNoteIds.value = selectedNoteIds.value.filter(x => x !== id)
    return
  }
  if (selectedNoteIds.value.length >= 10) {
    store.toast('单次最多融合 10 条经验', 'info')
    return
  }
  selectedNoteIds.value = [...selectedNoteIds.value, id]
}
async function handleBringExtracted(text: DraftText, done: () => void) {
  const ok = await bringKnowledge(text)
  if (ok) done()
}
const favoritingIds = ref<Set<number>>(new Set())
const discoveredTagCounts = ref<Map<string, number>>(new Map())

// Modals state
const lightbox = ref<{
  projectId: number
  noteId: number
  item: ProjectNoteAttachment
} | null>(null)

const historyModal = reactive({
  open: false,
  note: null as ProjectNote | null,
  loading: false,
  error: '',
  items: [] as ProjectNoteHistoryEntry[],
  eventMap: new Map<number, string>(),
  remediationMap: new Map<number, { title: string; plan: EventRemediationPlanType }>()
})

let listReqSeq = 0
let historyReqSeq = 0
let projectsReqSeq = 0
let sessionSeq = 0
let activeAbort: AbortController | null = null
let searchTimer: ReturnType<typeof setTimeout> | null = null
let lastSyncedSignature = ''

const currentReturnPath = computed(() => route.fullPath || '/knowledge')

const projectMap = computed(() => {
  const map = new Map<number, ProjectListItem>()
  for (const p of projects.value) map.set(p.id, p)
  return map
})

async function bringKnowledge(text: DraftText, link?: DraftFormLink) {
  if (text.scene !== 'knowledge' || !text.project_id) return false
  const project = projectMap.value.get(text.project_id)
  if (!project || !canPublishNote(project, store)) {
    store.toast('没有该项目的发布权限，请先保存为个人草稿。', 'info')
    return false
  }
  return bringToProjectBoard(router, currentReturnPath.value, text, link)
}

const sortedProjects = computed(() => {
  return projects.value
    .filter((p) => !p.deleted)
    .slice()
    .sort((a, b) => {
      const aArch = store.isArchivedProject(a)
      const bArch = store.isArchivedProject(b)
      if (aArch !== bArch) return aArch ? 1 : -1
      return a.name.localeCompare(b.name, 'zh-CN')
    })
})

const publishableProjects = computed(() => sortedProjects.value.filter(project => canPublishNote(project, store)))

const hotTags = computed(() => {
  const counts = new Map<string, number>(discoveredTagCounts.value)
  for (const note of items.value) {
    for (const tag of noteTags(note)) {
      counts.set(tag, Math.max(counts.get(tag) || 0, 1))
    }
  }
  return Array.from(counts.entries())
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
    .slice(0, 14)
    .map(([tag]) => tag)
})

const hasActiveFilters = computed(() =>
  Boolean(
    appliedQuery.value ||
      selectedProjectId.value ||
      selectedCategory.value ||
      selectedTag.value ||
      favoriteOnly.value ||
      pinnedOnly.value
  )
)

function firstQueryString(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

function readFiltersFromRoute() {
  const qRaw = firstQueryString(route.query.q).trim().slice(0, SEARCH_MAX_LEN)
  const pid = parsePositiveIntQuery(route.query.project_id)
  const catRaw = firstQueryString(route.query.category).trim()
  const cat = VALID_CATEGORIES.has(catRaw) ? (catRaw as ProjectNoteCategory) : ''
  const tagRaw = firstQueryString(route.query.tag).trim().slice(0, TAG_MAX_LEN)
  const fav = firstQueryString(route.query.favorite) === '1'
  const pin = firstQueryString(route.query.pinned) === '1'
  const pg = parsePositiveIntQuery(route.query.page) || 1
  const ps = restoredPageSize(route.query.page_size, PAGE_SIZES)

  appliedQuery.value = qRaw
  searchInput.value = qRaw
  selectedProjectId.value = pid
  selectedCategory.value = cat
  selectedTag.value = tagRaw
  tagInput.value = tagRaw
  favoriteOnly.value = fav
  pinnedOnly.value = pin
  page.value = pg
  pageSize.value = ps
}

function buildQueryObject(): LocationQueryRaw {
  const query: LocationQueryRaw = {}
  if (appliedQuery.value) query.q = appliedQuery.value
  if (selectedProjectId.value) query.project_id = String(selectedProjectId.value)
  if (selectedCategory.value) query.category = selectedCategory.value
  if (selectedTag.value) query.tag = selectedTag.value
  if (favoriteOnly.value) query.favorite = '1'
  if (pinnedOnly.value) query.pinned = '1'
  if (page.value > 1) query.page = String(page.value)
  if (pageSize.value !== DEFAULT_PAGE_SIZE) query.page_size = String(pageSize.value)
  return query
}

function currentStateSignature(): string {
  return JSON.stringify({
    q: appliedQuery.value,
    project_id: selectedProjectId.value || 0,
    category: selectedCategory.value,
    tag: selectedTag.value,
    favorite: favoriteOnly.value ? 1 : 0,
    pinned: pinnedOnly.value ? 1 : 0,
    page: page.value,
    page_size: pageSize.value
  })
}

async function syncRouteQuery() {
  const nextQuery = buildQueryObject()
  lastSyncedSignature = currentStateSignature()
  await router.replace({ path: '/knowledge', query: nextQuery })
}

function updateDiscoveredTags(list: ProjectNote[]) {
  const next = new Map(discoveredTagCounts.value)
  for (const note of list) {
    for (const tag of noteTags(note)) {
      if (!tag) continue
      next.set(tag, (next.get(tag) || 0) + 1)
    }
  }
  if (next.size > 60) {
    const trimmed = Array.from(next.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 60)
    discoveredTagCounts.value = new Map(trimmed)
  } else {
    discoveredTagCounts.value = next
  }
}

async function loadProjects(fresh = false) {
  const seq = ++projectsReqSeq
  try {
    const list = await api.listProjects(fresh ? 'fresh' : 'navigation')
    if (seq !== projectsReqSeq) return
    projects.value = Array.isArray(list) ? list : []
  } catch {
    // Non-blocking: note cards already carry project_name from backend
  }
}

async function loadKnowledge(mode: 'initial' | 'filter' | 'silent' = 'filter') {
  if (activeAbort) {
    activeAbort.abort()
    activeAbort = null
  }
  const controller = new AbortController()
  activeAbort = controller
  const seq = ++listReqSeq

  if (mode === 'initial') {
    loading.value = true
    loadError.value = ''
  } else if (mode === 'filter') {
    filtering.value = true
    loadError.value = ''
  }

  try {
    const res = await api.listKnowledge(
      {
        q: appliedQuery.value || undefined,
        project_id: selectedProjectId.value || undefined,
        category: selectedCategory.value || undefined,
        tag: selectedTag.value || undefined,
        favorite: favoriteOnly.value ? 1 : undefined,
        pinned: pinnedOnly.value ? 1 : undefined,
        page: page.value,
        page_size: pageSize.value
      },
      controller.signal
    )
    if (seq !== listReqSeq) return
    items.value = Array.isArray(res.items) ? res.items : []
    if (extractNoteId.value && !items.value.some((note) => note.id === extractNoteId.value)) {
      extractNoteId.value = null
    }
    if (historyModal.note && !items.value.some((note) =>
      note.id === historyModal.note?.id && note.can_edit
    )) closeHistoryModal()
    if (lightbox.value && !items.value.some((note) =>
      note.id === lightbox.value?.noteId &&
      noteAttachments(note).some((att) => att.id === lightbox.value?.item.id)
    )) closeLightbox()
    total.value = Number(res.total) || 0
    if (res.page && res.page !== page.value) {
      page.value = res.page
      void syncRouteQuery()
    }
    updateDiscoveredTags(items.value)
    loadError.value = ''
  } catch (err) {
    if (seq !== listReqSeq || controller.signal.aborted) return
    if (err instanceof DOMException && err.name === 'AbortError') return
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) clearPrivateState()
    loadError.value = err instanceof Error ? err.message : '加载经验知识库失败'
    if (mode !== 'silent') store.notifyError(err, '加载经验知识库失败')
  } finally {
    if (seq === listReqSeq) {
      loading.value = false
      filtering.value = false
      if (activeAbort === controller) activeAbort = null
    }
  }
}

function applyFilterChange(resetToFirstPage = true) {
  if (resetToFirstPage) page.value = 1
  void syncRouteQuery()
  void loadKnowledge('filter')
}

function onSearchInput() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  const clean = searchInput.value.trim().slice(0, SEARCH_MAX_LEN)
  if (!clean && appliedQuery.value) {
    appliedQuery.value = ''
    applyFilterChange(true)
    return
  }
  searchTimer = setTimeout(() => {
    searchTimer = null
    const next = searchInput.value.trim().slice(0, SEARCH_MAX_LEN)
    if (next === appliedQuery.value) return
    appliedQuery.value = next
    applyFilterChange(true)
  }, 220)
}

function filterByKeyword(kw: string) {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  const next = kw.trim().slice(0, SEARCH_MAX_LEN)
  searchInput.value = next
  appliedQuery.value = next
  applyFilterChange(true)
}

function onProjectChange(event: Event) {
  const raw = (event.target as HTMLSelectElement).value
  const pid = raw ? Number(raw) : null
  selectedProjectId.value = pid && Number.isFinite(pid) && pid > 0 ? pid : null
  applyFilterChange(true)
}

function selectCategory(cat: ProjectNoteCategory | '') {
  if (selectedCategory.value === cat) return
  selectedCategory.value = cat
  applyFilterChange(true)
}

function submitTagInput() {
  const clean = tagInput.value.trim().slice(0, TAG_MAX_LEN)
  tagInput.value = clean
  if (selectedTag.value === clean) return
  selectedTag.value = clean
  applyFilterChange(true)
}

function toggleTagFilter(tag: string) {
  const clean = tag.trim().slice(0, TAG_MAX_LEN)
  const next = selectedTag.value === clean ? '' : clean
  selectedTag.value = next
  tagInput.value = next
  applyFilterChange(true)
}

function clearTagFilter() {
  if (!selectedTag.value && !tagInput.value) return
  selectedTag.value = ''
  tagInput.value = ''
  applyFilterChange(true)
}

function toggleFavoriteOnly() {
  favoriteOnly.value = !favoriteOnly.value
  applyFilterChange(true)
}

function togglePinnedOnly() {
  pinnedOnly.value = !pinnedOnly.value
  applyFilterChange(true)
}

function resetAllFilters() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  searchInput.value = ''
  appliedQuery.value = ''
  selectedProjectId.value = null
  selectedCategory.value = ''
  tagInput.value = ''
  selectedTag.value = ''
  favoriteOnly.value = false
  pinnedOnly.value = false
  applyFilterChange(true)
}

function onPageUpdate(nextPage: number) {
  if (page.value === nextPage) return
  page.value = nextPage
  void syncRouteQuery()
  void loadKnowledge('filter')
}

function onPageSizeUpdate(nextSize: number) {
  if (pageSize.value === nextSize) return
  pageSize.value = nextSize
  page.value = 1
  void syncRouteQuery()
  void loadKnowledge('filter')
}

function isExpanded(noteId: number): boolean {
  return expandedIds.value.has(noteId)
}

function toggleExpand(noteId: number) {
  const next = new Set(expandedIds.value)
  if (next.has(noteId)) next.delete(noteId)
  else next.add(noteId)
  expandedIds.value = next
}

function projectNameOf(note: ProjectNote): string {
  return note.project_name || projectMap.value.get(note.project_id)?.name || `项目 #${note.project_id}`
}

async function toggleFavorite(note: ProjectNote) {
  if (favoritingIds.value.has(note.id)) return
  const session = sessionSeq
  const nextSet = new Set(favoritingIds.value)
  nextSet.add(note.id)
  favoritingIds.value = nextSet

  const targetFav = !Boolean(note.favorite)
  try {
    const res = await api.toggleProjectNoteFavorite(note.project_id, note.id, targetFav)
    if (session !== sessionSeq) return
    const updatedFav = Boolean(res.favorite)
    const found = items.value.find((item) => item.id === note.id)
    if (found) found.favorite = updatedFav
    store.emitLiveSync('knowledge', { projectId: note.project_id })
    if (favoriteOnly.value || activeAbort) {
      void loadKnowledge('filter')
    }
  } catch (err) {
    if (session !== sessionSeq) return
    store.notifyError(err, targetFav ? '收藏经验失败' : '取消收藏失败')
  } finally {
    if (session === sessionSeq) favoritingIds.value.delete(note.id)
  }
}

function openLightbox(projectId: number, noteId: number, item: ProjectNoteAttachment) {
  lightbox.value = { projectId, noteId, item }
}

function closeLightbox() {
  lightbox.value = null
}

async function openHistoryModal(note: ProjectNote) {
  if (!note.can_edit) return
  historyModal.open = true
  historyModal.note = note
  historyModal.loading = true
  historyModal.error = ''
  historyModal.items = []
  historyModal.eventMap = new Map(noteEvents(note).map((e) => [e.id, e.title]))
  historyModal.remediationMap = new Map(
    noteRemediations(note).map((r) => [r.id, { title: r.title, plan: r.plan }])
  )

  const seq = ++historyReqSeq
  try {
    const [historyList, opts] = await Promise.all([
      api.listProjectNoteHistory(note.project_id, note.id),
      api.getProjectNoteOptions(note.project_id).catch(() => null)
    ])
    if (seq !== historyReqSeq) return
    if (opts) {
      for (const ev of opts.events || []) {
        historyModal.eventMap.set(ev.id, ev.title)
      }
      for (const rem of opts.remediations || []) {
        historyModal.remediationMap.set(rem.id, { title: rem.title, plan: rem.plan })
      }
    }
    historyModal.items = Array.isArray(historyList) ? historyList : []
  } catch (err) {
    if (seq !== historyReqSeq) return
    historyModal.error = err instanceof Error ? err.message : '加载修改历史失败'
  } finally {
    if (seq === historyReqSeq) {
      historyModal.loading = false
    }
  }
}

function closeHistoryModal() {
  ++historyReqSeq
  historyModal.open = false
  historyModal.note = null
  historyModal.loading = false
  historyModal.error = ''
  historyModal.items = []
  historyModal.eventMap.clear()
  historyModal.remediationMap.clear()
}

function clearPrivateState() {
  ++sessionSeq
  ++listReqSeq
  ++projectsReqSeq
  activeAbort?.abort()
  if (searchTimer) clearTimeout(searchTimer)
  closeHistoryModal()
  closeLightbox()
  items.value = []
  projects.value = []
  total.value = 0
  expandedIds.value.clear()
  extractNoteId.value = null
  favoritingIds.value.clear()
  discoveredTagCounts.value.clear()
  loading.value = false
  filtering.value = false
}

watch(
  [() => store.state.user?.id, () => store.state.user?.role],
  ([uid, role]) => {
    clearPrivateState()
    if (!uid || role === 'pending') return
    void loadProjects(true)
    void loadKnowledge('initial')
  }
)

function resolveHistoryEvent(eventId: number): string {
  return historyModal.eventMap.get(eventId) || `事件 #${eventId}`
}

function resolveHistoryRemediation(remId: number): string {
  const found = historyModal.remediationMap.get(remId)
  if (!found) return `整改 #${remId}`
  return `[${planLabel(found.plan)}] ${found.title}`
}

watch(
  () => route.query,
  () => {
    readFiltersFromRoute()
    const sig = currentStateSignature()
    if (sig === lastSyncedSignature) return
    lastSyncedSignature = sig
    void loadKnowledge('filter')
  }
)

let offLiveSync: (() => void) | null = null

onMounted(() => {
  readFiltersFromRoute()
  lastSyncedSignature = currentStateSignature()
  void loadProjects()
  void loadKnowledge('initial')
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project') void loadProjects(true)
    if (ev.kind === 'knowledge' || ev.kind === 'project' || ev.kind === 'event' || ev.kind === 'todo') {
      void loadKnowledge('silent')
    }
  })
})

onBeforeUnmount(() => {
  ++sessionSeq
  ++projectsReqSeq
  ++listReqSeq
  ++historyReqSeq
  if (activeAbort) {
    activeAbort.abort()
    activeAbort = null
  }
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <section class="kb-page">
    <!-- 顶部标题栏 -->
    <header class="page-hd kb-header">
      <div>
        <h1 class="t-h1">经验知识库</h1>
      </div>
      <div class="flex items-center gap-2" style="flex-wrap: wrap">
        <PersonalDrafts ref="personal" scene="knowledge" :projects="projects" :bring="bringKnowledge" />
        <span v-if="!loading && !loadError" class="tag tag-processing t-num">
          共 {{ total }} 条经验
        </span>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="loading || filtering"
          @click="loadKnowledge('filter')"
        >
          刷新
        </button>
      </div>
    </header>

    <!-- 紧凑蓝白检索面板 -->
    <div class="kb-filter-card">
      <div class="kb-filter-top">
        <form class="kb-search-form" @submit.prevent="filterByKeyword(searchInput)">
          <input
            v-model="searchInput"
            type="search"
            class="input kb-search-input"
            :maxlength="SEARCH_MAX_LEN"
            aria-label="跨项目检索经验"
            placeholder="搜索标题、正文、项目、标签、附件名或 Jira 编号"
            @input="onSearchInput"
          />
          <button type="submit" class="btn btn-primary btn-sm">
            检索
          </button>
        </form>

        <select
          class="select kb-project-select"
          :value="selectedProjectId ?? ''"
          aria-label="所属项目筛选"
          @change="onProjectChange"
        >
          <option value="">全部项目</option>
          <option
            v-if="selectedProjectId && !projectMap.has(selectedProjectId)"
            :value="selectedProjectId"
          >
            项目 #{{ selectedProjectId }}
          </option>
          <option v-for="proj in sortedProjects" :key="proj.id" :value="proj.id">
            {{ proj.name }}{{ store.isArchivedProject(proj) ? '（已归档）' : '' }}
          </option>
        </select>

        <form class="kb-tag-form" @submit.prevent="submitTagInput">
          <input
            v-model="tagInput"
            type="search"
            class="input kb-tag-input"
            :maxlength="TAG_MAX_LEN"
            aria-label="按标签筛选"
            placeholder="按标签筛选"
            @change="submitTagInput"
          />
          <button
            v-if="selectedTag"
            type="button"
            class="kb-active-tag-pill"
            :title="`清除标签筛选：${selectedTag}`"
            @click="clearTagFilter"
          >
            #{{ selectedTag }} ×
          </button>
        </form>

        <div class="kb-toggle-group">
          <button
            type="button"
            class="pill-btn pill-fav"
            :class="{ active: favoriteOnly }"
            :aria-pressed="favoriteOnly"
            @click="toggleFavoriteOnly"
          >
            {{ favoriteOnly ? '★ 仅看我的收藏' : '☆ 仅看我的收藏' }}
          </button>
          <button
            type="button"
            class="pill-btn pill-pin"
            :class="{ active: pinnedOnly }"
            :aria-pressed="pinnedOnly"
            @click="togglePinnedOnly"
          >
            仅看置顶
          </button>
          <button
            v-if="hasActiveFilters"
            type="button"
            class="btn btn-text btn-sm"
            @click="resetAllFilters"
          >
            清空筛选
          </button>
        </div>
      </div>

      <div class="kb-filter-bottom">
        <div class="kb-category-pills" role="group" aria-label="经验分类">
          <button
            type="button"
            class="pill-btn"
            :class="{ active: selectedCategory === '' }"
            @click="selectCategory('')"
          >
            全部
          </button>
          <button
            v-for="cat in CATEGORY_OPTIONS"
            :key="cat.value"
            type="button"
            class="pill-btn"
            :class="{ active: selectedCategory === cat.value }"
            @click="selectCategory(cat.value)"
          >
            {{ cat.label }}
          </button>
        </div>

        <div v-if="hotTags.length > 0" class="kb-hot-tags">
          <span class="t-xs t-3">热门标签：</span>
          <button
            v-for="tag in hotTags"
            :key="`hot-${tag}`"
            type="button"
            class="kb-tag-chip is-clickable"
            :class="{ active: selectedTag === tag }"
            @click="toggleTagFilter(tag)"
          >
            #{{ tag }}
          </button>
        </div>
      </div>
    </div>

    <!-- 加载态 / 错误态 / 空态 -->
    <div v-if="loading" class="panel kb-state-panel">
      <div class="skeleton" style="width: 38%" />
      <div class="skeleton" style="width: 88%" />
      <div class="skeleton" style="width: 72%" />
    </div>

    <div v-else-if="loadError" class="panel empty kb-state-panel">
      <div class="ico">!</div>
      <p>{{ loadError }}</p>
      <button type="button" class="btn" @click="loadKnowledge('initial')">重新加载</button>
    </div>

    <div v-else-if="items.length === 0" class="panel empty kb-state-panel">
      <div class="ico">▤</div>
      <p v-if="hasActiveFilters">没有符合条件的经验</p>
      <p v-else>暂无经验</p>
      <p v-if="!hasActiveFilters" class="t-xs t-3 mb-0">
        在项目详情的「项目留言板」发布经验后，这里会自动收录。
      </p>
      <div v-else class="mt-2">
        <button type="button" class="btn btn-sm" @click="resetAllFilters">重置全部筛选</button>
      </div>
    </div>

    <!-- 经验卡片列表 -->
    <template v-else>
      <div v-if="selectedNotes.length > 0" class="kb-fuse-bar" role="region" aria-label="多条经验融合">
        <span class="t-sm">已选 <strong class="t-num">{{ selectedNotes.length }}</strong> / 10 条经验</span>
        <button type="button" class="btn btn-sm btn-primary" @click="fuseModalOpen = true">
          <AiMark /> 融合提炼 SOP
        </button>
        <button type="button" class="btn btn-sm btn-text" @click="selectedNoteIds = []">清空选择</button>
      </div>
      <div class="kb-list" :class="{ 'is-filtering': filtering }">
        <article
          v-for="note in items"
          :key="note.id"
          class="kb-card"
          :class="{ 'is-pinned': note.pinned, 'is-expanded': isExpanded(note.id) }"
        >
          <!-- 卡片头部 -->
          <div class="kb-card-hd">
            <div class="kb-card-title-wrap">
              <input
                type="checkbox"
                class="kb-select-check"
                :checked="selectedNoteIds.includes(note.id)"
                :aria-label="`勾选「${note.title}」用于融合提炼`"
                @change="toggleNoteSelection(note.id)"
              />
              <span v-if="note.pinned" class="tag tag-warning kb-pin-badge">置顶·必读</span>
              <span class="tag" :class="categoryMeta(note.category).tagClass">
                {{ categoryMeta(note.category).label }}
              </span>
              <RouterLink
                class="kb-project-badge"
                :to="
                  buildProjectDetailLocation(note.project_id, {
                    from: currentReturnPath,
                    tab: 'board',
                    noteId: note.id
                  })
                "
                :title="`进入项目「${projectNameOf(note)}」留言板并定位该经验`"
              >
                <span class="kb-proj-dot" aria-hidden="true" />{{ projectNameOf(note) }}
              </RouterLink>
              <h3 class="kb-card-title" @click="toggleExpand(note.id)">
                {{ note.title }}
              </h3>
            </div>

            <div class="kb-card-actions">
              <button
                type="button"
                class="kb-fav-btn"
                :class="{ 'is-fav': note.favorite }"
                :disabled="favoritingIds.has(note.id)"
                :aria-pressed="Boolean(note.favorite)"
                @click="toggleFavorite(note)"
              >
                {{ note.favorite ? '★ 已收藏' : '☆ 收藏' }}
              </button>
              <button
                type="button"
                class="link-btn kb-ai-link"
                aria-haspopup="dialog"
                @click="extractNoteId = note.id"
              >
                <AiMark /> 提炼处理步骤
              </button>
              <button
                type="button"
                class="link-btn"
                :aria-expanded="isExpanded(note.id)"
                @click="toggleExpand(note.id)"
              >
                {{ isExpanded(note.id) ? '收起正文' : '展开全文' }}
              </button>
              <button
                v-if="note.can_edit"
                type="button"
                class="link-btn"
                @click="openHistoryModal(note)"
              >
                修改历史
              </button>
            </div>
          </div>

          <!-- 自定义标签与关联事件/整改/Jira -->
          <div
            v-if="
              noteTags(note).length ||
              noteEvents(note).length ||
              noteRemediations(note).length ||
              noteJiraKeys(note).length
            "
            class="kb-relations-row"
          >
            <button
              v-for="tag in noteTags(note)"
              :key="`t-${note.id}-${tag}`"
              type="button"
              class="kb-tag-chip is-clickable"
              :class="{ active: selectedTag === tag }"
              :title="`点击按标签「${tag}」筛选`"
              @click="toggleTagFilter(tag)"
            >
              #{{ tag }}
            </button>

            <RouterLink
              v-for="ev in noteEvents(note)"
              :key="`ev-${note.id}-${ev.id}`"
              class="kb-rel-chip is-event"
              :to="
                buildProjectDetailLocation(note.project_id, {
                  from: currentReturnPath,
                  tab: 'events',
                  event: ev.id
                })
              "
              :title="
                ev.occurred_at
                  ? `查看关联生产事件：${ev.title}（${formatEventTime(ev.occurred_at)}）`
                  : `查看关联生产事件：${ev.title}`
              "
            >
              <span>事件：{{ ev.title }}</span>
              <span v-if="formatEventTime(ev.occurred_at)" class="kb-ev-time t-num">
                · {{ formatEventTime(ev.occurred_at) }}
              </span>
            </RouterLink>

            <RouterLink
              v-for="rem in noteRemediations(note)"
              :key="`rem-${note.id}-${rem.id}`"
              class="kb-rel-chip is-remediation"
              :to="
                buildProjectDetailLocation(note.project_id, {
                  from: currentReturnPath,
                  tab: 'events',
                  event: rem.event_id
                })
              "
              :title="`查看关联${planLabel(rem.plan)}：${rem.title}`"
            >
              {{ planLabel(rem.plan) }}：{{ rem.title }}
            </RouterLink>

            <button
              v-for="jk in noteJiraKeys(note)"
              :key="`jk-${note.id}-${jk}`"
              type="button"
              class="kb-rel-chip is-jira t-num"
              :class="{ active: appliedQuery.toUpperCase() === jk.toUpperCase() }"
              :title="`检索关联工单 ${jk}`"
              @click="filterByKeyword(appliedQuery.toUpperCase() === jk.toUpperCase() ? '' : jk)"
            >
              Jira：{{ jk }}
            </button>
          </div>

          <!-- 正文：折叠摘要 vs 展开完整 Markdown -->
          <div
            v-if="!isExpanded(note.id)"
            class="kb-excerpt-wrap"
            @click="toggleExpand(note.id)"
          >
            <p class="kb-card-excerpt">{{ noteExcerpt(note.content) }}</p>
          </div>

          <div v-if="isExpanded(note.id)" class="kb-expanded-body">
            <div class="md-body">
              <template v-for="(block, bIdx) in parseMarkdownBlocks(note.content)" :key="bIdx">
                <h2 v-if="block.type === 'heading' && block.level === 2" class="md-h2">
                  <KnowledgeInline :content="block.tokens" />
                </h2>
                <h3 v-else-if="block.type === 'heading' && block.level === 3" class="md-h3">
                  <KnowledgeInline :content="block.tokens" />
                </h3>
                <h4 v-else-if="block.type === 'heading'" class="md-h4">
                  <KnowledgeInline :content="block.tokens" />
                </h4>
                <pre v-else-if="block.type === 'code'" class="md-code-block"><code>{{ block.code }}</code></pre>
                <ul v-else-if="block.type === 'ul'" class="md-list">
                  <li v-for="(item, lIdx) in block.items" :key="lIdx">
                    <KnowledgeInline :content="item" />
                  </li>
                </ul>
                <ol v-else-if="block.type === 'ol'" class="md-list md-ol">
                  <li v-for="(item, lIdx) in block.items" :key="lIdx">
                    <KnowledgeInline :content="item" />
                  </li>
                </ol>
                <blockquote v-else-if="block.type === 'blockquote'" class="md-quote">
                  <p v-for="(qLine, qIdx) in block.lines" :key="qIdx">
                    <KnowledgeInline :content="qLine" />
                  </p>
                </blockquote>
                <p v-else-if="block.type === 'paragraph'" class="md-p">
                  <template v-for="(pLine, pIdx) in block.lines" :key="pIdx">
                    <br v-if="pIdx > 0" />
                    <KnowledgeInline :content="pLine" />
                  </template>
                </p>
              </template>
            </div>
          </div>

          <!-- 附件列表下载与图片预览（紧凑直达） -->
          <div v-if="noteAttachments(note).length > 0" class="kb-attachments">
            <div v-if="noteImages(note).length > 0" class="kb-image-strip">
              <div v-for="att in noteImages(note)" :key="`img-${att.id}`" class="kb-image-item">
                <button
                  type="button"
                  class="kb-thumb-btn"
                  :title="`点击预览图片：${att.filename}`"
                  @click="openLightbox(note.project_id, note.id, att)"
                >
                  <img
                    :src="api.noteAttachmentUrl(note.project_id, note.id, att.id, true)"
                    :alt="att.filename"
                    loading="lazy"
                    class="kb-thumb-img"
                  />
                </button>
                <div class="kb-image-caption">
                  <span class="ellipsis" :title="att.filename">{{ att.filename }}</span>
                  <div class="flex items-center justify-between gap-1">
                    <span class="t-xs t-3 t-num">{{ formatFileSize(att.size) }}</span>
                    <a
                      class="link-btn"
                      :href="api.noteAttachmentUrl(note.project_id, note.id, att.id, false)"
                      :download="att.filename"
                    >
                      下载
                    </a>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="noteFiles(note).length > 0" class="kb-file-chips">
              <a
                v-for="att in noteFiles(note)"
                :key="`file-${att.id}`"
                class="kb-file-chip"
                :href="api.noteAttachmentUrl(note.project_id, note.id, att.id, false)"
                :download="att.filename"
                :title="`下载附件：${att.filename} (${formatFileSize(att.size)})`"
              >
                <span class="kb-file-name-wrap">
                  <svg class="ico-clip" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                    <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                  </svg>
                  <span>{{ att.filename }}</span>
                </span>
                <span class="t-3 t-num">({{ formatFileSize(att.size) }})</span>
                <span class="t-primary">下载</span>
              </a>
            </div>
          </div>

          <!-- 底部元信息栏 -->
          <div class="kb-card-foot t-xs t-3">
            <div class="kb-meta-left">
              <span>作者：{{ note.author_name || store.personName(note.author) }}</span>
              <template v-if="note.updated_by && note.updated_by !== note.author">
                <span>·</span>
                <span>最后更新：{{ note.updated_by_name || store.personName(note.updated_by) }}</span>
              </template>
              <span>·</span>
              <span class="t-num">更新于 {{ formatDateTime(note.updated_at).slice(0, 16) }}</span>
              <span>·</span>
              <span class="t-num">v{{ note.version }}</span>
            </div>
            <RouterLink
              class="link-btn"
              :to="
                buildProjectDetailLocation(note.project_id, {
                  from: currentReturnPath,
                  tab: 'board',
                  noteId: note.id
                })
              "
            >
              前往原项目打开 →
            </RouterLink>
          </div>
        </article>
      </div>

      <CompactPagination
        :page="page"
        :page-size="pageSize"
        :total="total"
        :page-sizes="[10, 20, 50]"
        :hide-single-page="false"
        unit="条经验"
        @update:page="onPageUpdate"
        @update:page-size="onPageSizeUpdate"
      />
    </template>

    <NoteExtractionModal
      v-if="extractNote"
      :key="extractNote.id"
      :note="extractNote"
      :personal="personal"
      :can-bring="personal?.canBring(extractNote.project_id)"
      @bring="handleBringExtracted"
      @close="extractNoteId = null"
    />
    <NoteExtractionModal
      v-else-if="fuseModalOpen && selectedNotes.length > 0"
      :key="`fuse-${selectedNoteIds.join('-')}`"
      :notes="selectedNotes"
      :personal="personal"
      :publishable-projects="publishableProjects"
      @bring="handleBringExtracted"
      @close="fuseModalOpen = false"
    />

    <!-- 图片原图预览灯箱 -->
    <AppModal
      :open="!!lightbox"
      :title="lightbox?.item.filename || '图片预览'"
      width="860px"
      @close="closeLightbox"
    >
      <div v-if="lightbox" class="lightbox-body">
        <img
          :src="api.noteAttachmentUrl(lightbox.projectId, lightbox.noteId, lightbox.item.id, true)"
          :alt="lightbox.item.filename"
          class="lightbox-img"
        />
        <div class="lightbox-meta t-xs t-3">
          <span>{{ lightbox.item.filename }}</span>
          <span>·</span>
          <span class="t-num">{{ formatFileSize(lightbox.item.size) }}</span>
          <template v-if="lightbox.item.uploader_name || lightbox.item.uploader">
            <span>·</span>
            <span>
              上传人：{{ lightbox.item.uploader_name || store.personName(lightbox.item.uploader) }}
            </span>
          </template>
        </div>
      </div>
      <template #footer>
        <button type="button" class="btn" @click="closeLightbox">关闭</button>
        <a
          v-if="lightbox"
          class="btn btn-primary"
          :href="api.noteAttachmentUrl(lightbox.projectId, lightbox.noteId, lightbox.item.id, false)"
          :download="lightbox.item.filename"
        >
          下载原图
        </a>
      </template>
    </AppModal>

    <!-- 修改历史弹窗 -->
    <AppModal
      :open="historyModal.open"
      :title="historyModal.note ? `修改历史 · ${historyModal.note.title}` : '修改历史'"
      width="740px"
      @close="closeHistoryModal"
    >
      <div v-if="historyModal.loading" class="empty">正在加载修改记录…</div>
      <div v-else-if="historyModal.error" class="form-error show" role="alert">
        {{ historyModal.error }}
      </div>
      <div v-else-if="!historyModal.items.length" class="empty">暂无修改记录</div>
      <div v-else class="history-list">
        <article
          v-for="(entry, idx) in historyModal.items"
          :key="`kb-ver-${entry.version}`"
          class="history-entry"
          :class="{ 'is-current': idx === 0 }"
        >
          <div class="history-entry-hd">
            <div class="flex items-center gap-2" style="flex-wrap: wrap">
              <span class="tag t-num" :class="idx === 0 ? 'tag-processing' : 'tag-default'">
                v{{ entry.version }}{{ idx === 0 ? ' · 当前版本' : '' }}
              </span>
              <span v-if="entry.pinned" class="tag tag-warning">置顶·必读</span>
              <span class="tag" :class="categoryMeta(entry.category).tagClass">
                {{ categoryMeta(entry.category).label }}
              </span>
              <strong class="t-sm t-1">{{ entry.title }}</strong>
            </div>
            <div class="t-xs t-3">
              <span>{{ entry.editor_name || store.personName(entry.editor) }}</span>
              <span> · </span>
              <span class="t-num">
                {{ entry.at ? formatDateTime(entry.at).slice(0, 16) : '历史时间未记录' }}
              </span>
            </div>
          </div>

          <div
            v-if="
              entry.tags?.length ||
              entry.event_ids?.length ||
              entry.remediation_ids?.length ||
              entry.jira_keys?.length ||
              entry.attachments?.length ||
              entry.attachments_known === false
            "
            class="history-entry-meta"
          >
            <span v-for="t in entry.tags" :key="`ht-${t}`" class="kb-tag-chip">#{{ t }}</span>
            <span v-for="eid in entry.event_ids" :key="`he-${eid}`" class="kb-rel-chip is-event">
              {{ resolveHistoryEvent(eid) }}
            </span>
            <span v-for="rid in entry.remediation_ids" :key="`hr-${rid}`" class="kb-rel-chip is-remediation">
              {{ resolveHistoryRemediation(rid) }}
            </span>
            <span v-for="jk in entry.jira_keys" :key="`hj-${jk}`" class="kb-rel-chip is-jira t-num">
              Jira：{{ jk }}
            </span>
            <span v-if="entry.attachments_known === false" class="kb-att-note t-xs t-3">
              <svg class="ico-clip" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
              </svg>
              <span>历史审计未记录附件名称</span>
            </span>
            <template v-else>
              <span v-for="fn in entry.attachments" :key="`ha-${fn}`" class="kb-att-note t-xs">
                <svg class="ico-clip" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                  <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                </svg>
                <span>{{ fn }}</span>
              </span>
            </template>
          </div>

          <pre class="history-content-box">{{ entry.content }}</pre>
        </article>
      </div>
      <template #footer>
        <button type="button" class="btn" @click="closeHistoryModal">关闭</button>
      </template>
    </AppModal>
  </section>
</template>

<style scoped>
.kb-page {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: var(--sp-3);
}

.kb-header {
  margin-bottom: 0;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.kb-header h1,
.kb-header p {
  margin: 0;
}

.kb-header p {
  margin-top: 4px;
}

.kb-filter-card {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.kb-filter-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.kb-search-form {
  flex: 1 1 220px;
  min-width: 180px;
  display: flex;
  align-items: center;
  gap: 6px;
}

.kb-search-input {
  flex: 1;
  min-width: 0;
}

.kb-project-select {
  width: auto;
  min-width: 136px;
  max-width: 200px;
  padding: 0 var(--sp-2);
}

.kb-tag-form {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  max-width: 100%;
  gap: 6px;
}

.kb-tag-input {
  width: clamp(128px, 10.5vw, 160px);
  padding: 0 var(--sp-2);
}

.kb-active-tag-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border: 1px solid var(--primary);
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.kb-toggle-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-filter-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--border-2);
}

.kb-category-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-hot-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.pill-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 4px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.35;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.pill-btn:hover {
  border-color: var(--primary-border);
  color: var(--primary);
  background: var(--primary-bg);
}

.pill-btn.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}

.pill-fav.active,
.pill-pin.active {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
}

.kb-state-panel {
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.kb-ev-time {
  opacity: 0.85;
  flex-shrink: 0;
}

.kb-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-3);
  transition: opacity 0.15s ease;
}

.kb-list.is-filtering {
  opacity: 0.65;
}

.kb-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow-wrap: anywhere;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.kb-card:hover {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-2);
}

.kb-card.is-pinned {
  border-left: 3px solid var(--warning);
  background: linear-gradient(90deg, var(--warning-bg) 0%, var(--bg-card) 10%);
}

.kb-card.is-expanded {
  border-color: var(--primary-border);
}

.kb-card-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.kb-card-title-wrap {
  display: flex;
  flex: 1 1 17rem;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  min-width: 0;
}

.kb-pin-badge {
  font-weight: 600;
}

.kb-project-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: var(--fs-xs);
  font-weight: 600;
  text-decoration: none;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.kb-project-badge:hover {
  background: var(--primary);
  border-color: var(--primary);
  color: var(--bg-card);
}

.kb-proj-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex-shrink: 0;
}

.ico-clip {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
}

.kb-file-name-wrap {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.kb-card-title {
  margin: 0;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  line-height: var(--lh-tight);
  cursor: pointer;
  overflow-wrap: anywhere;
}

.kb-card-title:hover {
  color: var(--primary);
}

.kb-card-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  max-width: 100%;
  gap: var(--sp-2);
}

.kb-card-actions > button {
  white-space: nowrap;
}

@media (max-width: 640px) {
  .kb-card-actions {
    flex-basis: 100%;
    column-gap: var(--sp-3);
  }
  .kb-card-actions > button {
    min-height: var(--ctl-sm);
  }
}

.kb-fav-btn {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.kb-fav-btn:hover:not(:disabled) {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
}

.kb-fav-btn.is-fav {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-weight: 600;
}

.kb-fav-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.kb-relations-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-tag-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  line-height: 1.3;
}

.kb-tag-chip.is-clickable {
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.kb-tag-chip.is-clickable:hover,
.kb-tag-chip.active {
  background: var(--primary);
  border-color: var(--primary);
  color: var(--bg-card);
}

.kb-rel-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: min(300px, 100%);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  line-height: 1.3;
  border: 1px solid var(--border);
  background: var(--bg-hover);
  color: var(--text-2);
  text-decoration: none;
}

.kb-rel-chip.is-event {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.kb-rel-chip.is-event:hover {
  border-color: var(--error);
}

.kb-rel-chip.is-remediation {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.kb-rel-chip.is-remediation:hover {
  border-color: var(--warning);
}

.kb-rel-chip.is-jira {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
  cursor: pointer;
}

.kb-rel-chip.is-jira:hover {
  border-color: var(--success);
}

.kb-rel-chip.is-jira.active {
  background: var(--success);
  border-color: var(--success);
  color: var(--bg-card);
  font-weight: 600;
}

.kb-excerpt-wrap {
  cursor: pointer;
}

.kb-card-excerpt {
  margin: 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  overflow: hidden;
}

.kb-expanded-body {
  padding: var(--sp-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-hover);
}

.kb-attachments {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding-top: var(--sp-1);
}

.kb-image-strip {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(145px, 1fr));
  gap: var(--sp-2);
}

.kb-image-item {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-card);
}

.kb-thumb-btn {
  display: block;
  padding: 0;
  border: none;
  background: var(--bg-hover);
  cursor: zoom-in;
  aspect-ratio: 16 / 10;
  overflow: hidden;
}

@supports not (aspect-ratio: 16 / 10) {
  .kb-thumb-btn {
    height: 140px;
  }
}

.kb-thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.kb-image-caption {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  font-size: var(--fs-xs);
  border-top: 1px solid var(--border-2);
}

.kb-file-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-file-chip {
  display: inline-flex;
  max-width: 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
  color: var(--text-1);
  font-size: var(--fs-xs);
  text-decoration: none;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.kb-file-chip:hover {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}

.kb-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding-top: 4px;
  border-top: 1px solid var(--border-2);
}

.kb-meta-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: var(--primary);
  font-size: var(--fs-xs);
  cursor: pointer;
  text-decoration: none;
}

.link-btn:hover {
  text-decoration: underline;
}

/* Markdown 正文样式 */
.md-body {
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.65;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.md-body > :first-child {
  margin-top: 0;
}

.md-body > :last-child {
  margin-bottom: 0;
}

.md-h2 {
  margin: var(--sp-3) 0 var(--sp-2);
  font-size: var(--fs-body);
  font-weight: 600;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--border);
}

.md-h3,
.md-h4 {
  margin: var(--sp-2) 0 var(--sp-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.md-p {
  margin: 0 0 var(--sp-2);
}

.md-list {
  margin: 0 0 var(--sp-2);
  padding-left: 1.4em;
}

.md-list li {
  margin-bottom: 3px;
}

.md-quote {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--primary-border);
  background: var(--bg-card);
  color: var(--text-2);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
}

.md-quote p {
  margin: 0;
}

.md-code-block {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-card);
  border: 1px solid var(--border);
  font-family: var(--font-num);
  font-size: var(--fs-xs);
  line-height: 1.55;
  overflow-x: auto;
  white-space: pre;
}

/* 灯箱与历史弹窗 */
.lightbox-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-3);
}

.lightbox-img {
  max-width: 100%;
  max-height: 68vh;
  object-fit: contain;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-hover);
}

.lightbox-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-fuse-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  margin-bottom: var(--sp-3);
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
}
.kb-select-check {
  flex: none;
  width: 15px;
  height: 15px;
  cursor: pointer;
}
.kb-ai-link {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  max-height: 64vh;
  overflow-y: auto;
}

.history-entry {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.history-entry.is-current {
  border-color: var(--primary-border);
  background: linear-gradient(180deg, var(--primary-bg) 0%, var(--bg-card) 28%);
}

.history-entry-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.history-entry-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.kb-att-note {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: var(--radius-full);
  background: var(--bg-hover);
  border: 1px solid var(--border);
  color: var(--text-2);
}

.history-content-box {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  max-height: 180px;
  overflow: auto;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  background: var(--bg-hover);
  font-family: var(--font-sans);
  font-size: var(--fs-xs);
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
