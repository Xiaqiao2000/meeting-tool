<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import AiMark from '@/components/AiMark.vue'
import AiSummaryTrigger from '@/components/AiSummaryTrigger.vue'
import AiWritingPanel from '@/components/AiWritingPanel.vue'
import NoteExtractionModal from '@/components/NoteExtractionModal.vue'
import PersonalDrafts from '@/components/PersonalDrafts.vue'
import {
  NOTE_CONTENT_LIMIT as CONTENT_MAX_LEN, NOTE_TITLE_LIMIT as TITLE_MAX_LEN,
  canPublishNote, focusDraftField, knowledgePreviewText, noteTextIssue, takeBoardTransfer,
  type DraftFormLink, type DraftText
} from '@/utils/personalDrafts'
import AppDrawer from '@/components/AppDrawer.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { ApiError, api } from '@/api/client'
import type {
  EventRemediationPlanType,
  Project,
  ProjectHandoverResponse,
  ProjectNote,
  ProjectNoteAttachment,
  ProjectNoteCategory,
  ProjectNoteHistoryEntry,
  ProjectNoteOptionsResponse,
  WritingGenerateResponse
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { copyText } from '@/utils/clipboard'
import { formatDateTime } from '@/utils/format'

const personal = ref<InstanceType<typeof PersonalDrafts> | null>(null)
const TAG_MAX_COUNT = 10
const TAG_MAX_LEN = 24
const LINK_MAX_COUNT = 20
const MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
const MAX_ATTACHMENT_COUNT = 10
const JIRA_KEY_RE = /^[A-Z][A-Z0-9_]*-\d+$/i
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/
const ATTACHMENT_ACCEPT =
  '.png,.jpg,.jpeg,.gif,.webp,.pdf,.txt,.md,.csv,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.zip,.log,.json,.yaml,.yml'

const ALLOWED_IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp'])
const ALLOWED_ATTACHMENT_EXTS = new Set([
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.webp',
  '.pdf',
  '.txt',
  '.md',
  '.csv',
  '.doc',
  '.docx',
  '.xls',
  '.xlsx',
  '.ppt',
  '.pptx',
  '.zip',
  '.log',
  '.json',
  '.yaml',
  '.yml'
])

const props = defineProps<{
  project: Project
  initialNoteId?: number | null
}>()

const store = useAppStore()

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

const CATEGORY_MAP = new Map<ProjectNoteCategory, CategoryOption>(
  CATEGORY_OPTIONS.map((item) => [item.value, item])
)

function categoryMeta(cat: string): CategoryOption {
  return CATEGORY_MAP.get(cat as ProjectNoteCategory) || CATEGORY_OPTIONS[4]!
}

function planLabel(plan: EventRemediationPlanType | string | undefined): string {
  return plan === 'long' ? '长期整改' : '短期整改'
}

function fileExt(filename: string): string {
  const idx = filename.lastIndexOf('.')
  return idx >= 0 ? filename.slice(idx).toLowerCase() : ''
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

function noteImageCount(note: ProjectNote | null | undefined): number {
  return noteAttachments(note).filter((a) => a.is_image).length
}

function noteTags(note: ProjectNote | null | undefined): string[] {
  return Array.isArray(note?.tags) ? note.tags : []
}

function noteEvents(note: ProjectNote | null | undefined): Array<{ id: number; title: string }> {
  return Array.isArray(note?.events) ? note.events : []
}

function noteRemediations(
  note: ProjectNote | null | undefined
): Array<{ id: number; title: string; event_id: number; plan: EventRemediationPlanType }> {
  return Array.isArray(note?.remediations) ? note.remediations : []
}

function noteJiraKeys(note: ProjectNote | null | undefined): string[] {
  return Array.isArray(note?.jira_keys) ? note.jira_keys : []
}

function hasNoteRelations(note: ProjectNote | null | undefined): boolean {
  return Boolean(
    noteEvents(note).length || noteRemediations(note).length || noteJiraKeys(note).length
  )
}

// List & Filter state
const loading = ref(true)
const filtering = ref(false)
const loadError = ref('')
const notes = ref<ProjectNote[]>([])
const pager = useClientPagination(notes, 10)

const searchQuery = ref('')
const selectedCategory = ref<ProjectNoteCategory | ''>('')
const selectedTag = ref('')
const tagFilterInput = ref('')
const favoriteOnly = ref(false)
const pinnedOnly = ref(false)
const discoveredTags = ref<string[]>([])
const favoritingIds = ref<Set<number>>(new Set())
const highlightedNoteId = ref<number | null>(null)
const handledInitialNoteId = ref<number | null>(null)
const extractNoteId = ref<number | null>(null)
const extractNote = computed(() => pager.items.value.find(note => note.id === extractNoteId.value))

let listReqSeq = 0
let optionsReqSeq = 0
let historyReqSeq = 0
let handoverReqSeq = 0
let boardGeneration = 0
let listPending = false
let searchTimer: ReturnType<typeof setTimeout> | null = null

const quickFilterTags = computed(() => {
  const counts = new Map<string, number>()
  for (const note of notes.value) {
    for (const tag of noteTags(note)) {
      counts.set(tag, (counts.get(tag) || 0) + 1)
    }
  }
  for (const tag of discoveredTags.value) {
    if (!counts.has(tag)) counts.set(tag, 0)
  }
  return Array.from(counts.entries())
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
    .slice(0, 12)
    .map(([tag]) => tag)
})

const hasSession = computed(() => Boolean(store.state.user?.active && !store.isPending.value))
const readDenied = ref(false)
const canReadBoard = computed(() => hasSession.value && !readDenied.value)

const canCreateNote = computed(() => canReadBoard.value && canPublishNote(props.project, store))

const canPinOnCreate = computed(() => {
  if (!canReadBoard.value) return false
  return store.isManager.value || store.isProjectReporter(props.project)
})

// Drawer state (view | create | edit)
type DrawerMode = 'view' | 'create' | 'edit'
const drawerOpen = ref(false)
const drawerMode = ref<DrawerMode>('view')
const activeNote = ref<ProjectNote | null>(null)
const editorPreview = ref(false)
const saving = ref(false)
const conflictActive = ref(false)
const conflictLatest = ref<ProjectNote | null>(null)
const conflictDeleted = ref(false)
const refreshingConflict = ref(false)
const draftReadOnly = computed(() =>
  drawerMode.value === 'edit' ? !activeNote.value?.can_edit : !canCreateNote.value
)
const editorOpen = computed(
  () =>
    drawerOpen.value &&
    (drawerMode.value === 'create' || drawerMode.value === 'edit') &&
    !draftReadOnly.value &&
    !conflictDeleted.value
)
const editingNote = computed<ProjectNote | null>(() =>
  drawerOpen.value && activeNote.value ? activeNote.value : null
)

const form = reactive({
  title: '',
  category: 'troubleshooting' as ProjectNoteCategory,
  pinned: false,
  content: '',
  tags: [] as string[],
  eventIds: [] as number[],
  remediationIds: [] as number[],
  jiraKeys: [] as string[],
  error: ''
})

const tagDraft = ref('')
const tagError = ref('')
const jiraDraft = ref('')
const jiraError = ref('')

// Candidate options state
const optionsLoading = ref(false)
const optionsError = ref('')
const optionsLoadedProjectId = ref<number | null>(null)
const noteOptions = ref<ProjectNoteOptionsResponse>({
  events: [],
  remediations: [],
  jira_keys: []
})

const mergedEventOptions = computed(() => {
  if (optionsLoadedProjectId.value === props.project.id) return noteOptions.value.events
  const map = new Map<number, { id: number; title: string }>()
  for (const item of noteOptions.value.events) {
    map.set(item.id, item)
  }
  for (const item of noteEvents(activeNote.value)) {
    if (!map.has(item.id)) map.set(item.id, item)
  }
  return Array.from(map.values())
})

const mergedRemediationOptions = computed(() => {
  if (optionsLoadedProjectId.value === props.project.id) return noteOptions.value.remediations
  const map = new Map<
    number,
    { id: number; title: string; event_id: number; plan: EventRemediationPlanType }
  >()
  for (const item of noteOptions.value.remediations) {
    map.set(item.id, item)
  }
  for (const item of noteRemediations(activeNote.value)) {
    if (!map.has(item.id)) map.set(item.id, item)
  }
  return Array.from(map.values())
})

const missingLinks = computed(() => {
  if (optionsLoadedProjectId.value !== props.project.id) return []
  const events = new Set(noteOptions.value.events.map((item) => item.id))
  const tasks = new Set(noteOptions.value.remediations.map((item) => item.id))
  return [
    ...form.eventIds.filter((id) => !events.has(id)).map((id) => ({ id, kind: '事件' })),
    ...form.remediationIds.filter((id) => !tasks.has(id)).map((id) => ({ id, kind: '整改' }))
  ]
})

const mergedJiraCandidates = computed(() => {
  if (optionsLoadedProjectId.value === props.project?.id) {
    return [...noteOptions.value.jira_keys]
  }
  const set = new Set<string>(noteOptions.value.jira_keys)
  for (const key of noteJiraKeys(activeNote.value)) {
    if (key) set.add(key)
  }
  return Array.from(set)
})

const jiraCandidateLookup = computed(() => {
  const map = new Map<string, string>()
  for (const key of noteOptions.value.jira_keys) {
    const clean = (key || '').trim()
    if (clean) map.set(clean.toUpperCase(), clean)
  }
  if (optionsLoadedProjectId.value !== props.project?.id) {
    for (const key of noteJiraKeys(activeNote.value)) {
      const clean = (key || '').trim()
      if (clean && !map.has(clean.toUpperCase())) {
        map.set(clean.toUpperCase(), clean)
      }
    }
  }
  return map
})

const eventTitleMap = computed(() => {
  const map = new Map<number, string>()
  for (const ev of mergedEventOptions.value) map.set(ev.id, ev.title)
  for (const n of notes.value) {
    for (const ev of noteEvents(n)) {
      if (!map.has(ev.id)) map.set(ev.id, ev.title)
    }
  }
  return map
})

const remediationMetaMap = computed(() => {
  const map = new Map<number, { title: string; plan: EventRemediationPlanType }>()
  for (const rem of mergedRemediationOptions.value) {
    map.set(rem.id, { title: rem.title, plan: rem.plan })
  }
  for (const n of notes.value) {
    for (const rem of noteRemediations(n)) {
      if (!map.has(rem.id)) map.set(rem.id, { title: rem.title, plan: rem.plan })
    }
  }
  return map
})

// Attachments state
interface PendingAttachment {
  key: string
  file: File
  name: string
  size: number
  isImage: boolean
  previewUrl: string | null
}

let pendingSeq = 1
const fileInputRef = ref<HTMLInputElement | null>(null)
const pendingFiles = ref<PendingAttachment[]>([])
const uploadingAttachments = ref(false)
const uploadProgressText = ref('')
const attachmentError = ref('')
const removedIds = ref<Set<number>>(new Set())
const lightboxAttachment = ref<{ noteId: number; item: ProjectNoteAttachment } | null>(null)

const activeImageAttachments = computed(() =>
  noteAttachments(activeNote.value).filter((a) => a.is_image)
)
const activeFileAttachments = computed(() =>
  noteAttachments(activeNote.value).filter((a) => !a.is_image)
)

const currentTotalAttachmentCount = computed(() => {
  const existing = drawerMode.value === 'edit' ? noteAttachments(activeNote.value).length : 0
  return existing - removedIds.value.size + pendingFiles.value.length
})

const canTogglePinInForm = computed(() => {
  if (drawerMode.value === 'edit' && activeNote.value) {
    return activeNote.value.can_pin && !draftReadOnly.value && !conflictDeleted.value
  }
  return canPinOnCreate.value
})

const drawerTitle = computed(() => {
  if (drawerMode.value === 'create') return '新建项目经验'
  if (drawerMode.value === 'edit') return '编辑项目经验'
  return activeNote.value?.title || '经验详情'
})

// Delete note modal state
const deleteModal = reactive({
  open: false,
  note: null as ProjectNote | null,
  busy: false,
  conflict: false,
  refreshing: false,
  error: '',
  notice: ''
})

// Revision history modal state
const historyModal = reactive({
  open: false,
  note: null as ProjectNote | null,
  loading: false,
  error: '',
  items: [] as ProjectNoteHistoryEntry[]
})

// Project handover modal state
const handoverModal = reactive({
  open: false,
  readingBrief: false,
  loading: false,
  error: '',
  data: null as ProjectHandoverResponse | null
})

function clearIfAccessLost(err: unknown, projectRead = false) {
  if (!(err instanceof ApiError)) return false
  // 单帖的历史、写权限与整个项目的阅读权限分开处理。
  if (err.status !== 401 && !(projectRead && (err.status === 403 || err.status === 404))) return false
  resetBoard()
  readDenied.value = true
  loadError.value = err.message || '当前账号或项目已不可用，请重新加载。'
  return true
}

async function loadNoteOptions(force = false) {
  const pid = props.project?.id
  if (!pid || Number.isNaN(pid)) return
  if (!force && optionsLoadedProjectId.value === pid && !optionsError.value) return
  const seq = ++optionsReqSeq
  optionsLoading.value = true
  optionsError.value = ''
  try {
    const res = await api.getProjectNoteOptions(pid)
    if (seq !== optionsReqSeq || props.project?.id !== pid) return
    noteOptions.value = {
      events: Array.isArray(res?.events) ? res.events : [],
      remediations: Array.isArray(res?.remediations) ? res.remediations : [],
      jira_keys: Array.isArray(res?.jira_keys) ? res.jira_keys : []
    }
    optionsLoadedProjectId.value = pid
  } catch (err) {
    if (seq !== optionsReqSeq || clearIfAccessLost(err, true)) return
    optionsError.value = err instanceof Error ? err.message : '加载关联候选项失败'
  } finally {
    if (seq === optionsReqSeq) {
      optionsLoading.value = false
    }
  }
}

function resetMetaFormInputs() {
  tagDraft.value = ''
  tagError.value = ''
  jiraDraft.value = ''
  jiraError.value = ''
}

function addTagsFromRaw(raw: string): boolean {
  const parts = raw
    .split(/[,，]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!parts.length) {
    tagDraft.value = ''
    tagError.value = ''
    return true
  }
  const next = [...form.tags]
  for (const seg of parts) {
    if (CONTROL_CHAR_RE.test(seg)) {
      tagError.value = `标签「${seg}」包含无效控制字符`
      return false
    }
    if (seg.length > TAG_MAX_LEN) {
      tagError.value = `标签「${seg.slice(0, 12)}…」超过 ${TAG_MAX_LEN} 字上限`
      return false
    }
    if (next.includes(seg)) continue
    if (next.length >= TAG_MAX_COUNT) {
      tagError.value = `每条经验最多添加 ${TAG_MAX_COUNT} 个自定义标签`
      return false
    }
    next.push(seg)
  }
  form.tags = next
  tagDraft.value = ''
  tagError.value = ''
  form.error = ''
  return true
}

function commitTagDraft() {
  if (!tagDraft.value.trim()) {
    tagDraft.value = ''
    tagError.value = ''
    return true
  }
  return addTagsFromRaw(tagDraft.value)
}

function onTagKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'Enter' || event.key === ',' || event.key === '，') {
    event.preventDefault()
    commitTagDraft()
  } else if (event.key === 'Backspace' && !tagDraft.value && form.tags.length > 0) {
    form.tags.pop()
    tagError.value = ''
  }
}

function onTagInput() {
  tagError.value = ''
  if (/[,，]/.test(tagDraft.value)) {
    addTagsFromRaw(tagDraft.value)
  }
}

function removeFormTag(tag: string) {
  form.tags = form.tags.filter((t) => t !== tag)
  tagError.value = ''
}

function toggleEventSelection(eventId: number) {
  const idx = form.eventIds.indexOf(eventId)
  if (idx >= 0) {
    form.eventIds.splice(idx, 1)
    form.error = ''
    return
  }
  if (form.eventIds.length >= LINK_MAX_COUNT) {
    store.toast(`最多关联 ${LINK_MAX_COUNT} 条生产事件`, 'error')
    return
  }
  form.eventIds.push(eventId)
  form.error = ''
}

function toggleRemediationSelection(remId: number) {
  const idx = form.remediationIds.indexOf(remId)
  if (idx >= 0) {
    form.remediationIds.splice(idx, 1)
    form.error = ''
    return
  }
  if (form.remediationIds.length >= LINK_MAX_COUNT) {
    store.toast(`最多关联 ${LINK_MAX_COUNT} 条整改待办`, 'error')
    return
  }
  form.remediationIds.push(remId)
  form.error = ''
}

function toggleJiraCandidate(key: string) {
  const idx = form.jiraKeys.indexOf(key)
  if (idx >= 0) {
    form.jiraKeys.splice(idx, 1)
    jiraError.value = ''
    form.error = ''
    return
  }
  if (form.jiraKeys.length >= LINK_MAX_COUNT) {
    jiraError.value = `最多关联 ${LINK_MAX_COUNT} 个 Jira 工单`
    return
  }
  form.jiraKeys.push(key)
  jiraError.value = ''
  form.error = ''
}

function addManualJiraFromRaw(raw: string): boolean {
  const parts = raw
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!parts.length) {
    jiraDraft.value = ''
    jiraError.value = ''
    return true
  }
  if (optionsLoading.value && optionsLoadedProjectId.value !== props.project?.id) {
    jiraError.value = '正在加载本项目已关联的 Jira 工单候选，请稍候再试'
    return false
  }
  const next = [...form.jiraKeys]
  for (const rawKey of parts) {
    if (rawKey.length > 100 || CONTROL_CHAR_RE.test(rawKey) || !JIRA_KEY_RE.test(rawKey)) {
      jiraError.value = '无法识别该单号，请选择本项目已关联的 Jira 工单'
      return false
    }
    const canonical = jiraCandidateLookup.value.get(rawKey.toUpperCase())
    if (!canonical) {
      jiraError.value = '无法识别该单号，请选择本项目已关联的 Jira 工单'
      return false
    }
    if (next.includes(canonical)) continue
    if (next.length >= LINK_MAX_COUNT) {
      jiraError.value = `最多关联 ${LINK_MAX_COUNT} 个 Jira 工单`
      return false
    }
    next.push(canonical)
  }
  form.jiraKeys = next
  jiraDraft.value = ''
  jiraError.value = ''
  form.error = ''
  return true
}

function commitJiraDraft(): boolean {
  if (!jiraDraft.value.trim()) {
    jiraDraft.value = ''
    jiraError.value = ''
    return true
  }
  return addManualJiraFromRaw(jiraDraft.value)
}

function onJiraKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'Enter' || event.key === ',' || event.key === '，') {
    event.preventDefault()
    commitJiraDraft()
  }
}

function removeFormJiraKey(key: string) {
  form.jiraKeys = form.jiraKeys.filter((k) => k !== key)
  jiraError.value = ''
}

function clearPendingFiles() {
  for (const item of pendingFiles.value) {
    if (item.previewUrl) {
      try {
        URL.revokeObjectURL(item.previewUrl)
      } catch {
        // ignore revoke failure
      }
    }
  }
  pendingFiles.value = []
  removedIds.value.clear()
  attachmentError.value = ''
  uploadProgressText.value = ''
}

function removePendingFile(key: string) {
  const idx = pendingFiles.value.findIndex((item) => item.key === key)
  if (idx < 0) return
  const removed = pendingFiles.value[idx]
  if (removed?.previewUrl) {
    try {
      URL.revokeObjectURL(removed.previewUrl)
    } catch {
      // ignore
    }
  }
  pendingFiles.value.splice(idx, 1)
  attachmentError.value = ''
}

function triggerFilePicker() {
  if (saving.value || uploadingAttachments.value || conflictDeleted.value) return
  fileInputRef.value?.click()
}

function validateSelectedFiles(files: File[]): { valid: File[]; errors: string[] } {
  const valid: File[] = []
  const errors: string[] = []
  const remaining = Math.max(0, MAX_ATTACHMENT_COUNT - currentTotalAttachmentCount.value)

  for (const file of files) {
    const ext = fileExt(file.name)
    if (!ext || !ALLOWED_ATTACHMENT_EXTS.has(ext)) {
      errors.push(`「${file.name}」格式不支持（仅支持常见图片及文档/日志，禁止 SVG）`)
      continue
    }
    if (file.size <= 0) {
      errors.push(`「${file.name}」为空文件，无法上传`)
      continue
    }
    if (file.size > MAX_ATTACHMENT_SIZE) {
      errors.push(`「${file.name}」超过 10MB 大小限制`)
      continue
    }
    if (valid.length >= remaining) {
      errors.push(`单条留言最多上传 ${MAX_ATTACHMENT_COUNT} 个附件，已跳过「${file.name}」`)
      continue
    }
    valid.push(file)
  }

  return { valid, errors }
}

function onFilesSelected(event: Event) {
  const input = event.target as HTMLInputElement | null
  const fileList = input?.files ? Array.from(input.files) : []
  if (input) input.value = ''
  if (!fileList.length) return

  attachmentError.value = ''
  const { valid, errors } = validateSelectedFiles(fileList)
  if (errors.length) {
    attachmentError.value = errors.join('；')
  }
  if (!valid.length) return

  for (const file of valid) {
    const ext = fileExt(file.name)
    const isImage = ALLOWED_IMAGE_EXTS.has(ext)
    let previewUrl: string | null = null
    if (isImage) {
      try {
        previewUrl = URL.createObjectURL(file)
      } catch {
        previewUrl = null
      }
    }
    pendingFiles.value.push({
      key: `pending-${pendingSeq++}`,
      file,
      name: file.name,
      size: file.size,
      isImage,
      previewUrl
    })
  }
}

function toggleAttachmentRemoval(id: number) {
  if (removedIds.value.has(id)) removedIds.value.delete(id)
  else removedIds.value.add(id)
}

function openLightbox(noteId: number, item: ProjectNoteAttachment) {
  lightboxAttachment.value = { noteId, item }
}

function closeLightbox() {
  lightboxAttachment.value = null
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

const renderedDetailBlocks = computed(() =>
  parseMarkdownBlocks(activeNote.value?.content || '')
)

const renderedPreviewBlocks = computed(() => parseMarkdownBlocks(form.content || ''))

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

function hasActiveFilters(): boolean {
  return Boolean(
    searchQuery.value.trim() ||
      selectedCategory.value ||
      selectedTag.value.trim() ||
      favoriteOnly.value ||
      pinnedOnly.value
  )
}

function recordDiscoveredTags(list: ProjectNote[]) {
  const seen = new Set(discoveredTags.value)
  for (const item of list) {
    for (const tag of noteTags(item)) {
      if (tag) seen.add(tag)
    }
  }
  discoveredTags.value = Array.from(seen).slice(0, 40)
}

function reconcileOpenNotes(rows: ProjectNote[]) {
  const find = (id: number) => rows.find((row) => row.id === id)
  const preview = lightboxAttachment.value
  if (preview && !noteAttachments(find(preview.noteId)).some((att) => att.id === preview.item.id)) {
    closeLightbox()
  }
  if (historyModal.note) {
    const latest = find(historyModal.note.id)
    if (latest?.can_edit) void openHistoryModal(latest)
    else closeHistoryModal()
  }
  if (deleteModal.note && !find(deleteModal.note.id)?.can_delete) {
    deleteModal.open = false
    deleteModal.note = null
  }
  if (handoverModal.open) void openHandoverModal()

  const editing = activeNote.value
  if (!drawerOpen.value || !editing) return
  const latest = find(editing.id)
  if (editing.can_edit && !latest?.can_edit) closeLightbox()
  if (drawerMode.value === 'view') {
    activeNote.value = latest ?? null
    if (!latest) drawerOpen.value = false
    return
  }

  // 刷新可见附件、关联及权限，正文、待上传文件和编辑基准仍由用户的草稿持有。
  if (!latest) {
    conflictActive.value = true
    conflictLatest.value = null
    conflictDeleted.value = true
    activeNote.value = { ...editing, attachments: [], events: [], remediations: [], jira_keys: [] }
    removedIds.value.clear()
    return
  }
  activeNote.value = { ...latest, version: editing.version }
  const ids = new Set(noteAttachments(latest).map((att) => att.id))
  removedIds.value = new Set([...removedIds.value].filter((id) => ids.has(id)))
  if (!latest.can_edit) resetConflictState()
  else if (latest.version !== editing.version) {
    conflictActive.value = true
    conflictLatest.value = latest
    conflictDeleted.value = false
  }
}

async function loadNotes(mode: 'initial' | 'filter' | 'silent' = 'initial') {
  const pid = props.project?.id
  if (!pid || Number.isNaN(pid) || !hasSession.value) return
  const seq = ++listReqSeq
  listPending = true
  if (mode === 'initial') {
    loading.value = true
    loadError.value = ''
  } else if (mode === 'filter') {
    filtering.value = true
  }

  try {
    const list = await api.listProjectNotes(pid, {
      q: searchQuery.value.trim() || undefined,
      category: selectedCategory.value || undefined,
      tag: selectedTag.value.trim() || undefined,
      favorite: favoriteOnly.value ? 1 : undefined,
      pinned: pinnedOnly.value ? 1 : undefined
    })
    if (seq !== listReqSeq) return
    // 筛选条件可能隐藏仍可读的帖子，不能据此判定其已被删除。
    const openIds = [
      drawerOpen.value ? activeNote.value?.id : null, historyModal.note?.id,
      deleteModal.note?.id, lightboxAttachment.value?.noteId
    ]
    const missing = openIds.some((id) => id && !list.some((item) => item.id === id))
    const scope = missing && hasActiveFilters() ? await api.listProjectNotes(pid) : list
    if (seq !== listReqSeq) return
    readDenied.value = false
    notes.value = list
    if (extractNoteId.value && !list.some((item) => item.id === extractNoteId.value)) {
      extractNoteId.value = null
    }
    recordDiscoveredTags(notes.value)
    loadError.value = ''

    reconcileOpenNotes(scope)
    if (!drawerOpen.value || drawerMode.value === 'view') applyInitialNoteFocus()
  } catch (err) {
    if (seq !== listReqSeq || clearIfAccessLost(err, true)) return
    if (mode !== 'silent') {
      loadError.value = err instanceof Error ? err.message : '加载项目留言板失败'
      store.notifyError(err, '加载项目留言板失败')
    }
  } finally {
    if (seq === listReqSeq) {
      listPending = false
      loading.value = false
      filtering.value = false
    }
  }
}

function applyInitialNoteFocus() {
  const targetId = props.initialNoteId
  if (!targetId || handledInitialNoteId.value === targetId) return
  const idx = notes.value.findIndex((n) => n.id === targetId)
  if (idx < 0) return
  handledInitialNoteId.value = targetId
  highlightedNoteId.value = targetId
  pager.goToIndex(idx)
  openViewDrawer(notes.value[idx]!)
  nextTick(() => {
    const el = document.querySelector(`[data-note-id="${targetId}"]`)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  })
}

function scheduleSearchLoad() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  const delay = searchQuery.value.trim() ? 180 : 0
  if (delay === 0) {
    pager.resetPage()
    void loadNotes('filter')
    return
  }
  searchTimer = setTimeout(() => {
    searchTimer = null
    pager.resetPage()
    void loadNotes('filter')
  }, delay)
}

function triggerSearchImmediate() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  pager.resetPage()
  void loadNotes('filter')
}

function selectCategory(cat: ProjectNoteCategory | '') {
  if (selectedCategory.value === cat) return
  selectedCategory.value = cat
  pager.resetPage()
  void loadNotes('filter')
}

function applyTagFilter(tag: string) {
  const clean = tag.trim().slice(0, TAG_MAX_LEN)
  const next = selectedTag.value === clean ? '' : clean
  selectedTag.value = next
  tagFilterInput.value = next
  pager.resetPage()
  void loadNotes('filter')
}

function submitTagFilterInput() {
  const clean = tagFilterInput.value.trim().slice(0, TAG_MAX_LEN)
  tagFilterInput.value = clean
  if (selectedTag.value === clean) return
  selectedTag.value = clean
  pager.resetPage()
  void loadNotes('filter')
}

function clearTagFilter() {
  if (!selectedTag.value && !tagFilterInput.value) return
  selectedTag.value = ''
  tagFilterInput.value = ''
  pager.resetPage()
  void loadNotes('filter')
}

function toggleFavoriteOnly() {
  favoriteOnly.value = !favoriteOnly.value
  pager.resetPage()
  void loadNotes('filter')
}

function togglePinnedOnly() {
  pinnedOnly.value = !pinnedOnly.value
  pager.resetPage()
  void loadNotes('filter')
}

function resetFilters() {
  searchQuery.value = ''
  selectedCategory.value = ''
  selectedTag.value = ''
  tagFilterInput.value = ''
  favoriteOnly.value = false
  pinnedOnly.value = false
  pager.resetPage()
  void loadNotes('filter')
}

async function toggleFavorite(note: ProjectNote) {
  if (favoritingIds.value.has(note.id)) return
  const generation = boardGeneration
  const nextSet = new Set(favoritingIds.value)
  nextSet.add(note.id)
  favoritingIds.value = nextSet

  const targetFav = !Boolean(note.favorite)
  try {
    const res = await api.toggleProjectNoteFavorite(props.project.id, note.id, targetFav)
    if (generation !== boardGeneration) return
    const updatedFav = Boolean(res.favorite)
    const target = notes.value.find((item) => item.id === note.id)
    if (target) target.favorite = updatedFav
    if (activeNote.value?.id === note.id) {
      activeNote.value = { ...activeNote.value, favorite: updatedFav }
    }
    store.emitLiveSync('knowledge', { projectId: props.project.id })
    if (listPending || favoriteOnly.value) {
      void loadNotes('silent')
    }
  } catch (err) {
    if (generation !== boardGeneration || clearIfAccessLost(err)) return
    if (err instanceof ApiError && [403, 404].includes(err.status)) void loadNotes('silent')
    store.notifyError(err, targetFav ? '收藏经验失败' : '取消收藏失败')
  } finally {
    if (generation === boardGeneration) favoritingIds.value.delete(note.id)
  }
}

async function openHistoryModal(note: ProjectNote) {
  if (!note.can_edit) return
  historyModal.open = true
  historyModal.note = note
  historyModal.loading = true
  historyModal.error = ''
  historyModal.items = []
  void loadNoteOptions(false)
  const seq = ++historyReqSeq
  try {
    const list = await api.listProjectNoteHistory(props.project.id, note.id)
    if (seq !== historyReqSeq) return
    historyModal.items = Array.isArray(list) ? list : []
  } catch (err) {
    if (seq !== historyReqSeq || clearIfAccessLost(err)) return
    if (err instanceof ApiError && [403, 404].includes(err.status)) {
      closeHistoryModal()
      void loadNotes('silent')
      return
    }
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
}

function resolveEventLabel(eventId: number): string {
  return eventTitleMap.value.get(eventId) || `事件 #${eventId}`
}

function resolveRemediationLabel(remId: number): string {
  const found = remediationMetaMap.value.get(remId)
  if (!found) return `整改 #${remId}`
  return `[${planLabel(found.plan)}] ${found.title}`
}

async function openHandoverModal() {
  if (!canReadBoard.value) return
  handoverModal.open = true
  handoverModal.readingBrief = false
  handoverModal.loading = true
  handoverModal.error = ''
  handoverModal.data = null
  const seq = ++handoverReqSeq
  try {
    const data = await api.getProjectHandover(props.project.id)
    if (seq !== handoverReqSeq) return
    handoverModal.data = data
  } catch (err) {
    if (seq !== handoverReqSeq || clearIfAccessLost(err, true)) return
    handoverModal.error = err instanceof Error ? err.message : '生成交接资料汇总失败'
  } finally {
    if (seq === handoverReqSeq) {
      handoverModal.loading = false
    }
  }
}

function closeHandoverModal() {
  ++handoverReqSeq
  handoverModal.open = false
  handoverModal.readingBrief = false
  handoverModal.loading = false
  handoverModal.error = ''
  handoverModal.data = null
}

function openHandoverNote(note: ProjectNote) {
  closeHandoverModal()
  openViewDrawer(note)
}

async function copyHandoverText() {
  const text = handoverModal.data?.text || ''
  if (!text) return
  const ok = await copyText(text)
  if (ok) {
    store.toast('交接资料全文已复制到剪贴板', 'success')
  } else {
    store.toast('复制失败，请手动选中文本框复制', 'error')
  }
}

function buildHandoverMarkdown(data: ProjectHandoverResponse): string {
  const lines: string[] = [
    `# ${data.project_name} · 项目交接资料`,
    '',
    `- **汇报人**：${data.reporter_name || data.reporter || '—'}`,
    `- **跟进人**：${data.followers?.length ? data.followers.join('、') : '暂未分配'}`,
    `- **当前项目风险**：${data.risk || '暂未填写'}`,
    `- **资料统计**：共 ${data.counts.notes} 条经验（置顶必读 ${data.counts.pinned} 条 · 附件 ${data.counts.attachments} 个）`,
    ''
  ]
  if (!data.items.length) {
    lines.push('> 当前项目暂无经验沉淀记录。')
    return lines.join('\n')
  }
  lines.push('---', '')
  data.items.forEach((item, idx) => {
    const cat = categoryMeta(item.category).label
    const pinPrefix = item.pinned ? '【置顶·必读】' : ''
    lines.push(`## ${idx + 1}. ${pinPrefix}[${cat}] ${item.title}`, '')
    lines.push(item.content || '（无正文）', '')
    const tags = noteTags(item)
    const events = noteEvents(item)
    const rems = noteRemediations(item)
    const jiras = noteJiraKeys(item)
    const atts = noteAttachments(item)
    if (tags.length) lines.push(`- **标签**：${tags.map((t) => `\`${t}\``).join('、')}`)
    if (events.length) lines.push(`- **关联生产事件**：${events.map((e) => e.title).join('、')}`)
    if (rems.length) {
      lines.push(
        `- **关联整改待办**：${rems.map((r) => `[${planLabel(r.plan)}] ${r.title}`).join('、')}`
      )
    }
    if (jiras.length) lines.push(`- **关联 Jira**：${jiras.map((k) => `\`${k}\``).join('、')}`)
    if (atts.length) lines.push(`- **附件清单**：${atts.map((a) => a.filename).join('、')}`)
    lines.push('')
  })
  return lines.join('\n')
}

function exportHandoverMarkdown() {
  const data = handoverModal.data
  if (!data) return
  const md = buildHandoverMarkdown(data)
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  const safeName = (data.project_name || props.project.name || '项目')
    .replace(/[\\/:*?"<>|]+/g, '_')
    .trim()
  link.href = url
  link.download = `${safeName}-项目交接资料.md`
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => {
    try {
      URL.revokeObjectURL(url)
    } catch {
      // ignore
    }
  }, 1000)
  store.toast('已导出 .md 交接文档', 'success')
}

function resetConflictState() {
  conflictActive.value = false
  conflictLatest.value = null
  conflictDeleted.value = false
}

function onApplyKnowledgeDraft(doc: WritingGenerateResponse, done: () => void) {
  if (!editorOpen.value) return
  const text = knowledgePreviewText(doc, props.project.id)
  if (form.title.trim()) text.title = form.title
  const issue = noteTextIssue(text)
  if (issue) return store.toast(issue, 'info')
  if (form.content.trim() && !window.confirm('是否用提炼结果替换当前正文？只填入编辑器，不自动保存。')) return
  form.title = text.title
  form.content = text.content.replace(/(## 处理步骤与原文依据\n+){2,}/g, '## 处理步骤与原文依据\n')
  editorPreview.value = false
  form.error = ''
  done()
  focusDraftField('note-content-input')
  store.toast('已填入正文，请核对后手动提交。', 'success')
}

function savePrivateForm() {
  return personal.value?.saveForm({
    scene: 'knowledge', project_id: props.project.id, title: form.title, content: form.content
  })
}

function bringNote(text: DraftText, link?: DraftFormLink) {
  if (text.scene !== 'knowledge' || text.project_id !== props.project.id) return false
  if (!canCreateNote.value) {
    store.toast('当前账号无权在此项目发布经验。', 'info')
    return false
  }
  const issue = noteTextIssue(text)
  if (issue) {
    store.toast(issue, 'info')
    return false
  }
  if (drawerOpen.value && drawerMode.value !== 'view' &&
      !window.confirm('带入新建会替换当前表单，尚未保存的内容和待上传附件会被放弃。已发布的原文不变。确定继续吗？')) return false
  openCreateDrawer()
  form.title = text.title
  form.content = text.content
  if (text.category) form.category = text.category
  form.tags = text.tags ? [...text.tags] : []
  if (text.event_ids?.length) form.eventIds = [...text.event_ids]
  if (text.remediation_ids?.length) form.remediationIds = [...text.remediation_ids]
  if (text.jira_keys?.length) form.jiraKeys = [...text.jira_keys]
  personal.value?.linkToForm(link)
  focusDraftField('note-content-input')
  store.toast('已带入新建经验（含分类、标签与关联），请核对后再发布。', 'success')
  return true
}

function handleBringExtracted(text: DraftText, done: () => void) {
  if (bringNote(text)) done()
}

function openViewDrawer(note: ProjectNote) {
  activeNote.value = note
  drawerMode.value = 'view'
  editorPreview.value = false
  clearPendingFiles()
  resetMetaFormInputs()
  resetConflictState()
  form.error = ''
  drawerOpen.value = true
}

function openCreateDrawer() {
  if (!canCreateNote.value) {
    store.toast('仅项目参与成员或管理员可新建项目经验', 'error')
    return
  }
  personal.value?.clearFormLink()
  activeNote.value = null
  drawerMode.value = 'create'
  editorPreview.value = false
  clearPendingFiles()
  resetMetaFormInputs()
  resetConflictState()
  form.title = ''
  form.category = selectedCategory.value || 'troubleshooting'
  form.pinned = false
  form.content = ''
  form.tags = selectedTag.value ? [selectedTag.value] : []
  form.eventIds = []
  form.remediationIds = []
  form.jiraKeys = []
  form.error = ''
  drawerOpen.value = true
  void loadNoteOptions(true)
}

function openEditDrawer(note: ProjectNote) {
  if (!note.can_edit) {
    store.toast('当前账号无权编辑该经验帖', 'error')
    return
  }
  personal.value?.clearFormLink()
  activeNote.value = note
  drawerMode.value = 'edit'
  editorPreview.value = false
  clearPendingFiles()
  resetMetaFormInputs()
  resetConflictState()
  form.title = note.title || ''
  form.category = (note.category || 'other') as ProjectNoteCategory
  form.pinned = Boolean(note.pinned)
  form.content = note.content || ''
  form.tags = [...noteTags(note)]
  form.eventIds = Array.isArray(note.event_ids)
    ? [...note.event_ids]
    : noteEvents(note).map((e) => e.id)
  form.remediationIds = Array.isArray(note.remediation_ids)
    ? [...note.remediation_ids]
    : noteRemediations(note).map((r) => r.id)
  form.jiraKeys = [...noteJiraKeys(note)]
  form.error = ''
  drawerOpen.value = true
  void loadNoteOptions(true)
}

function closeDrawer() {
  if (saving.value || personal.value?.busy || refreshingConflict.value || uploadingAttachments.value) return
  drawerOpen.value = false
  activeNote.value = null
  clearPendingFiles()
  resetMetaFormInputs()
  resetConflictState()
}

function cancelEdit() {
  if (drawerMode.value === 'edit' && activeNote.value && !conflictDeleted.value) {
    openViewDrawer(conflictLatest.value ?? activeNote.value)
  } else {
    closeDrawer()
  }
}

async function refreshLatestConflictNote(showToast = false) {
  const target = activeNote.value
  const pid = props.project?.id
  if (!target || !pid || refreshingConflict.value) return
  const generation = boardGeneration
  const revision = listReqSeq
  refreshingConflict.value = true
  try {
    const list = await api.listProjectNotes(pid)
    if (generation !== boardGeneration || revision !== listReqSeq || activeNote.value?.id !== target.id) return
    const latest = (Array.isArray(list) ? list : []).find((n) => n.id === target.id) || null
    reconcileOpenNotes(list)
    if (latest && !latest.can_edit) return
    conflictLatest.value = latest
    conflictDeleted.value = !latest
    if (showToast) {
      if (latest) {
        store.toast(`已刷新最新版本（v${latest.version}），当前草稿已保留`, 'info')
      } else {
        store.toast('该经验帖已被其他人删除，您的草稿已保留供复制', 'error', 4000)
      }
    }
  } catch (err) {
    if (generation !== boardGeneration || clearIfAccessLost(err, true)) return
    if (showToast) {
      store.notifyError(err, '刷新最新版本失败')
    }
  } finally {
    if (generation === boardGeneration) refreshingConflict.value = false
  }
}

function rebaseDraftOnLatest() {
  if (!conflictLatest.value) return
  activeNote.value = conflictLatest.value
  const ids = new Set(noteAttachments(activeNote.value).map((a) => a.id))
  removedIds.value = new Set([...removedIds.value].filter((id) => ids.has(id)))
  resetConflictState()
  form.error = ''
  store.toast(`已切换至最新版本基准（v${activeNote.value.version}），当前草稿已保留`, 'success')
}

function loadLatestOverwriteDraft() {
  if (!conflictLatest.value) return
  const latest = conflictLatest.value
  personal.value?.clearFormLink()
  activeNote.value = latest
  clearPendingFiles()
  resetMetaFormInputs()
  form.title = latest.title || ''
  form.category = (latest.category || 'other') as ProjectNoteCategory
  form.pinned = Boolean(latest.pinned)
  form.content = latest.content || ''
  form.tags = [...noteTags(latest)]
  form.eventIds = Array.isArray(latest.event_ids)
    ? [...latest.event_ids]
    : noteEvents(latest).map((e) => e.id)
  form.remediationIds = Array.isArray(latest.remediation_ids)
    ? [...latest.remediation_ids]
    : noteRemediations(latest).map((r) => r.id)
  form.jiraKeys = [...noteJiraKeys(latest)]
  form.error = ''
  resetConflictState()
  store.toast('已加载服务端最新内容', 'info')
}

async function submitNote() {
  if (saving.value || personal.value?.busy || refreshingConflict.value || uploadingAttachments.value ||
      conflictDeleted.value || draftReadOnly.value) return
  if (currentTotalAttachmentCount.value > MAX_ATTACHMENT_COUNT) {
    attachmentError.value = '单条留言最多上传 10 个附件'
    return
  }
  if (missingLinks.value.length) {
    form.error = '部分关联已失效，请移除后再保存。'
    return
  }
  if (!commitTagDraft()) {
    form.error = tagError.value
    return
  }
  if (!commitJiraDraft()) {
    form.error = jiraError.value
    return
  }

  const title = form.title.trim()
  const content = form.content.trim()

  if (!title) {
    form.error = '请填写经验标题'
    return
  }
  if (title.length > TITLE_MAX_LEN) {
    form.error = `标题最长 ${TITLE_MAX_LEN} 个字`
    return
  }
  if (!content) {
    form.error = '请填写经验正文内容'
    return
  }
  if (content.length > CONTENT_MAX_LEN) {
    form.error = `正文最长 ${CONTENT_MAX_LEN} 个字`
    return
  }
  if (form.tags.length > TAG_MAX_COUNT) {
    form.error = `自定义标签最多 ${TAG_MAX_COUNT} 个`
    return
  }
  if (form.tags.some((t) => t.length > TAG_MAX_LEN)) {
    form.error = `单个标签最长 ${TAG_MAX_LEN} 个字`
    return
  }
  if (
    form.eventIds.length > LINK_MAX_COUNT ||
    form.remediationIds.length > LINK_MAX_COUNT ||
    form.jiraKeys.length > LINK_MAX_COUNT
  ) {
    form.error = `事件、整改待办与 Jira 工单关联项各自最多 ${LINK_MAX_COUNT} 项`
    return
  }
  if (
    optionsLoadedProjectId.value === props.project.id &&
    form.jiraKeys.some((k) => !jiraCandidateLookup.value.has(k.toUpperCase()))
  ) {
    jiraError.value = '无法识别该单号，请选择本项目已关联的 Jira 工单'
    form.error = jiraError.value
    return
  }

  form.error = ''
  attachmentError.value = ''
  saving.value = true
  const generation = boardGeneration
  try {
    const editing = drawerMode.value === 'edit' ? activeNote.value : null
    const payload = {
      title,
      category: form.category,
      content,
      tags: [...form.tags],
      event_ids: [...form.eventIds],
      remediation_ids: [...form.remediationIds],
      jira_keys: [...form.jiraKeys],
      ...((editing ? editing.can_pin : canPinOnCreate.value) ? { pinned: form.pinned } : {})
    }
    let saved: ProjectNote
    if (pendingFiles.value.length || removedIds.value.size) {
      uploadingAttachments.value = true
      uploadProgressText.value = '正在保存正文与附件…'
      saved = await api.saveProjectNoteWithAttachments(
        props.project.id,
        { ...payload, ...(editing ? { id: editing.id, version: editing.version } : {}) },
        pendingFiles.value.map((item) => item.file),
        [...removedIds.value]
      )
    } else if (editing) {
      saved = await api.updateProjectNote(props.project.id, editing.id, {
        ...payload,
        version: editing.version
      })
    } else {
      saved = await api.createProjectNote(props.project.id, payload)
    }
    if (generation !== boardGeneration || draftReadOnly.value) return
    clearPendingFiles()
    resetMetaFormInputs()
    store.toast(editing ? '经验帖已更新' : '经验帖已发布', 'success')
    activeNote.value = saved
    drawerMode.value = 'view'
    editorPreview.value = false
    resetConflictState()
    store.emitLiveSync('project', { projectId: props.project.id })
    store.emitLiveSync('knowledge', { projectId: props.project.id })
    await loadNotes('silent')
  } catch (err) {
    if (generation !== boardGeneration || clearIfAccessLost(err)) return
    if (err instanceof ApiError && err.status === 403) void loadNotes('silent')
    if (err instanceof ApiError && err.status === 404 && drawerMode.value === 'edit' && activeNote.value) {
      conflictActive.value = true
      conflictLatest.value = null
      conflictDeleted.value = true
      form.error = '该经验帖已被其他人删除，当前草稿已完整保留供复制'
      store.toast('该经验帖已被其他人删除，您的草稿已保留供复制', 'error', 4200)
      await loadNotes('silent')
    } else if (err instanceof ApiError && err.status === 409 && drawerMode.value === 'edit' && activeNote.value) {
      conflictActive.value = true
      form.error = err.message || '该经验帖已被其他人修改，当前草稿已完整保留，请刷新最新版本后核对保存'
      store.toast('保存存在版本冲突，当前草稿已保留', 'error', 4200)
      await Promise.all([loadNotes('silent'), refreshLatestConflictNote(false), loadNoteOptions(true)])
    } else {
      form.error = err instanceof Error ? err.message : '保存失败，请重试'
      store.notifyError(err, drawerMode.value === 'edit' ? '更新经验帖失败' : '发布经验帖失败')
    }
  } finally {
    if (generation === boardGeneration) {
      uploadingAttachments.value = false
      uploadProgressText.value = ''
      saving.value = false
    }
  }
}

function askDeleteNote(note: ProjectNote) {
  if (!note.can_delete) {
    store.toast('当前账号无权删除该经验帖', 'error')
    return
  }
  deleteModal.note = note
  deleteModal.conflict = false
  deleteModal.error = ''
  deleteModal.notice = ''
  deleteModal.open = true
}

function closeDeleteModal() {
  if (deleteModal.busy || deleteModal.refreshing) return
  deleteModal.open = false
  deleteModal.note = null
  deleteModal.conflict = false
  deleteModal.error = ''
  deleteModal.notice = ''
}

async function refreshDeleteConflict() {
  const target = deleteModal.note
  if (!target || deleteModal.busy || deleteModal.refreshing) return
  const generation = boardGeneration
  deleteModal.refreshing = true
  deleteModal.error = ''
  deleteModal.notice = ''
  try {
    const list = await api.listProjectNotes(props.project.id)
    if (generation !== boardGeneration || deleteModal.note?.id !== target.id) return
    const latest = (Array.isArray(list) ? list : []).find((n) => n.id === target.id) || null
    void loadNotes('silent')
    if (latest && !latest.can_delete) {
      deleteModal.open = false
      deleteModal.note = null
      return
    }
    if (!latest) {
      deleteModal.open = false
      deleteModal.note = null
      if (activeNote.value?.id === target.id) {
        drawerOpen.value = false
        activeNote.value = null
      }
      store.toast('该经验帖已被删除', 'info')
      return
    }
    deleteModal.note = latest
    deleteModal.conflict = false
    deleteModal.notice = `已同步最新版本（v${latest.version}），核对后可再次点击确认删除。`
  } catch (err) {
    if (generation !== boardGeneration || clearIfAccessLost(err, true)) return
    deleteModal.error = err instanceof Error ? err.message : '刷新最新版本失败'
  } finally {
    if (generation === boardGeneration) deleteModal.refreshing = false
  }
}

async function confirmDeleteNote() {
  const target = deleteModal.note
  if (!target?.can_delete || deleteModal.busy || deleteModal.refreshing) return
  const generation = boardGeneration
  deleteModal.busy = true
  deleteModal.error = ''
  deleteModal.notice = ''
  deleteModal.conflict = false
  try {
    await api.deleteProjectNote(props.project.id, target.id, target.version)
    if (generation !== boardGeneration) return
    deleteModal.open = false
    deleteModal.note = null
    if (activeNote.value?.id === target.id) {
      drawerOpen.value = false
      activeNote.value = null
    }
    store.toast('经验帖已删除', 'success')
    store.emitLiveSync('project', { projectId: props.project.id })
    store.emitLiveSync('knowledge', { projectId: props.project.id })
    await loadNotes('silent')
  } catch (err) {
    if (generation !== boardGeneration || clearIfAccessLost(err)) return
    if (err instanceof ApiError && err.status === 403) void loadNotes('silent')
    if (err instanceof ApiError && err.status === 404) {
      deleteModal.open = false
      deleteModal.note = null
      if (activeNote.value?.id === target.id) {
        drawerOpen.value = false
        activeNote.value = null
      }
      store.toast('该经验帖已被删除', 'info')
      void loadNotes('silent')
      return
    }
    deleteModal.error = err instanceof Error ? err.message : '删除失败，请重试'
    if (err instanceof ApiError && err.status === 409) {
      deleteModal.conflict = true
    } else {
      store.notifyError(err, '删除经验帖失败')
    }
  } finally {
    if (generation === boardGeneration) deleteModal.busy = false
  }
}

function resetBoard() {
  ++boardGeneration
  ++listReqSeq
  ++optionsReqSeq
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = null
  listPending = false
  loading.value = false
  filtering.value = false
  notes.value = []
  searchQuery.value = ''
  selectedCategory.value = ''
  selectedTag.value = ''
  tagFilterInput.value = ''
  favoriteOnly.value = false
  pinnedOnly.value = false
  favoritingIds.value.clear()
  discoveredTags.value = []
  optionsLoadedProjectId.value = null
  optionsLoading.value = false
  optionsError.value = ''
  noteOptions.value = { events: [], remediations: [], jira_keys: [] }
  highlightedNoteId.value = null
  handledInitialNoteId.value = null
  extractNoteId.value = null
  drawerOpen.value = false
  activeNote.value = null
  drawerMode.value = 'view'
  saving.value = false
  refreshingConflict.value = false
  uploadingAttachments.value = false
  editorPreview.value = false
  Object.assign(form, {
    title: '', category: 'troubleshooting', content: '', pinned: false,
    tags: [], eventIds: [], remediationIds: [], jiraKeys: [], error: ''
  })
  clearPendingFiles()
  resetMetaFormInputs()
  resetConflictState()
  deleteModal.busy = false
  deleteModal.refreshing = false
  closeDeleteModal()
  closeLightbox()
  closeHistoryModal()
  closeHandoverModal()
  pager.resetPage()
}

watch(
  [() => props.project.id, () => store.state.user?.id, () => store.state.user?.role, hasSession],
  () => {
    resetBoard()
    readDenied.value = false
    void loadNotes('initial')
  }
)

watch([() => props.project.id, () => props.project.reporter], ([pid], [oldPid]) => {
  if (pid === oldPid) void loadNotes('silent')
})

watch(
  () => pager.page.value,
  () => {
    if (extractNoteId.value && !pager.items.value.some((item) => item.id === extractNoteId.value)) {
      extractNoteId.value = null
    }
  }
)

watch(
  () => props.initialNoteId,
  () => {
    applyInitialNoteFocus()
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  void loadNotes('initial')
  const transferred = takeBoardTransfer(props.project.id)
  if (transferred) bringNote(transferred.text, transferred.link)
  offSync = store.onLiveSync((ev) => {
    const sameProject = !ev.projectId || ev.projectId === props.project.id
    const sharedEvent = ev.kind === 'event' && props.project.group_kind === 'events'
    if (!sharedEvent && !(sameProject && ['project', 'knowledge', 'todo', 'event'].includes(ev.kind))) return
    if (!canReadBoard.value) return
    if (ev.kind !== 'knowledge') {
      optionsLoadedProjectId.value = null
      if (drawerOpen.value && drawerMode.value !== 'view') void loadNoteOptions(true)
    }
    void loadNotes('silent')
  })
})

onBeforeUnmount(() => {
  ++boardGeneration
  ++listReqSeq
  ++optionsReqSeq
  ++historyReqSeq
  ++handoverReqSeq
  clearPendingFiles()
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  if (offSync) offSync()
})
</script>

<template>
  <div class="notes-panel">
    <!-- 顶部工具栏与筛选 -->
    <div class="notes-toolbar">
      <div class="notes-toolbar-top">
        <div class="flex items-center gap-2" style="flex-wrap: wrap">
          <span class="t-body t-1" style="font-weight: 600">项目留言板 · 经验库</span>
          <span v-if="!loading && !loadError" class="t-xs t-3">
            共 <span class="t-num">{{ notes.length }}</span> 条经验
          </span>
          <span class="t-xs t-3">· 沉淀架构链路、发布变更、排障经验与交接要点，支持标签、事件/整改/Jira 关联与跨项目检索</span>
        </div>
        <div class="flex items-center gap-2" style="flex-wrap: wrap">
          <PersonalDrafts v-if="canReadBoard" ref="personal" scene="knowledge" :projects="[project]"
            :project-id="project.id" :bring="bringNote" :disabled="saving || refreshingConflict || uploadingAttachments" />
          <button v-if="canReadBoard" type="button" class="btn btn-sm" @click="openHandoverModal">
            交接资料汇总
          </button>
          <button type="button" class="btn btn-sm" :disabled="loading || filtering" @click="loadNotes('filter')">
            刷新
          </button>
          <button
            v-if="canCreateNote"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openCreateDrawer"
          >
            + 新建经验
          </button>
        </div>
      </div>

      <div class="notes-filter-row">
        <form class="notes-search-form" @submit.prevent="triggerSearchImmediate">
          <input
            v-model="searchQuery"
            type="search"
            class="input notes-search-input"
            aria-label="搜索项目经验"
            placeholder="搜索标题、正文或标签…"
            @input="scheduleSearchLoad"
          />
        </form>

        <div class="notes-category-pills" role="group" aria-label="按分类筛选">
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

        <form class="notes-tag-filter-form" @submit.prevent="submitTagFilterInput">
          <input
            v-model="tagFilterInput"
            type="search"
            class="input notes-tag-filter-input"
            :maxlength="TAG_MAX_LEN"
            aria-label="按标签筛选"
            placeholder="按标签筛选"
            @change="submitTagFilterInput"
          />
          <button
            v-if="selectedTag"
            type="button"
            class="tag-clear-chip"
            :title="`清除标签筛选：${selectedTag}`"
            @click="clearTagFilter"
          >
            #{{ selectedTag }} ×
          </button>
        </form>

        <button
          type="button"
          class="pill-btn pill-fav-toggle"
          :class="{ active: favoriteOnly }"
          :aria-pressed="favoriteOnly"
          @click="toggleFavoriteOnly"
        >
          {{ favoriteOnly ? '★ 仅看收藏' : '☆ 仅看收藏' }}
        </button>

        <button
          type="button"
          class="pill-btn pill-pin-toggle"
          :class="{ active: pinnedOnly }"
          :aria-pressed="pinnedOnly"
          @click="togglePinnedOnly"
        >
          仅看置顶
        </button>

        <button
          v-if="hasActiveFilters()"
          type="button"
          class="btn btn-text btn-sm"
          @click="resetFilters"
        >
          清空筛选
        </button>
      </div>

      <div v-if="quickFilterTags.length > 0" class="notes-quick-tags">
        <span class="t-xs t-3">标签：</span>
        <button
          v-for="tag in quickFilterTags"
          :key="tag"
          type="button"
          class="note-tag-chip is-clickable"
          :class="{ active: selectedTag === tag }"
          @click="applyTagFilter(tag)"
        >
          #{{ tag }}
        </button>
      </div>
    </div>

    <!-- 加载态 -->
    <div v-if="loading" class="panel notes-state-panel">
      <div class="skeleton" style="width: 34%" />
      <div class="skeleton" style="width: 85%" />
      <div class="skeleton" style="width: 68%" />
    </div>

    <!-- 错误态 -->
    <div v-else-if="loadError" class="panel empty notes-state-panel">
      <div class="ico">!</div>
      <p>{{ loadError }}</p>
      <button type="button" class="btn" @click="loadNotes('initial')">重新加载</button>
    </div>

    <!-- 空态 -->
    <div v-else-if="notes.length === 0" class="panel empty notes-state-panel">
      <div class="ico">▤</div>
      <p v-if="hasActiveFilters()">没有符合筛选条件的经验帖</p>
      <p v-else>本项目暂无经验</p>
      <p v-if="!hasActiveFilters() && !canCreateNote" class="t-xs t-3 mb-0">
        项目成员、系统 SRE 和系统管理员可发布经验
      </p>
      <div class="flex items-center gap-2 mt-2">
        <button v-if="hasActiveFilters()" type="button" class="btn btn-sm" @click="resetFilters">
          查看全部经验
        </button>
        <button
          v-if="canCreateNote"
          type="button"
          class="btn btn-primary btn-sm"
          @click="openCreateDrawer"
        >
          + 新建经验
        </button>
      </div>
    </div>

    <!-- 卡片列表 -->
    <template v-else>
      <div class="notes-list" :class="{ 'is-filtering': filtering }">
        <article
          v-for="note in pager.items.value"
          :key="note.id"
          :data-note-id="note.id"
          class="note-card"
          :class="{
            'is-pinned': note.pinned,
            'is-highlighted': highlightedNoteId === note.id
          }"
          tabindex="0"
          role="button"
          @click="openViewDrawer(note)"
          @keydown.enter.self="openViewDrawer(note)"
        >
          <div class="note-card-hd">
            <div class="note-card-badges">
              <span v-if="note.pinned" class="tag tag-warning note-pin-badge">置顶·必读</span>
              <span class="tag" :class="categoryMeta(note.category).tagClass">
                {{ categoryMeta(note.category).label }}
              </span>
              <h3 class="note-card-title">{{ note.title }}</h3>
            </div>
            <div class="note-card-actions" @click.stop>
              <button
                type="button"
                class="fav-star-btn"
                :class="{ 'is-fav': note.favorite }"
                :disabled="favoritingIds.has(note.id)"
                :aria-pressed="Boolean(note.favorite)"
                :title="note.favorite ? '取消收藏' : '收藏该经验'"
                @click="toggleFavorite(note)"
              >
                {{ note.favorite ? '★ 已收藏' : '☆ 收藏' }}
              </button>
              <button
                v-if="canReadBoard"
                type="button"
                class="link-btn"
                aria-haspopup="dialog"
                @click="extractNoteId = note.id"
              >
                <AiMark /> 提炼处理步骤
              </button>
              <button type="button" class="link-btn" @click="openViewDrawer(note)">查看全文</button>
              <button
                v-if="note.can_edit"
                type="button"
                class="link-btn"
                @click="openHistoryModal(note)"
              >
                修改历史
              </button>
              <button
                v-if="note.can_edit"
                type="button"
                class="link-btn"
                @click="openEditDrawer(note)"
              >
                编辑
              </button>
              <button
                v-if="note.can_delete"
                type="button"
                class="link-btn t-error"
                @click="askDeleteNote(note)"
              >
                删除
              </button>
            </div>
          </div>

          <div
            v-if="noteTags(note).length > 0 || hasNoteRelations(note)"
            class="note-card-relations"
            @click.stop
          >
            <button
              v-for="tag in noteTags(note)"
              :key="`tag-${tag}`"
              type="button"
              class="note-tag-chip is-clickable"
              :class="{ active: selectedTag === tag }"
              :title="`按标签「${tag}」筛选`"
              @click="applyTagFilter(tag)"
            >
              #{{ tag }}
            </button>
            <span
              v-for="ev in noteEvents(note)"
              :key="`ev-${ev.id}`"
              class="note-rel-chip is-event"
              :title="`关联生产事件：${ev.title}`"
            >
              事件：{{ ev.title }}
            </span>
            <span
              v-for="rem in noteRemediations(note)"
              :key="`rem-${rem.id}`"
              class="note-rel-chip is-remediation"
              :title="`关联${planLabel(rem.plan)}：${rem.title}`"
            >
              {{ planLabel(rem.plan) }}：{{ rem.title }}
            </span>
            <span
              v-for="jk in noteJiraKeys(note)"
              :key="`jira-${jk}`"
              class="note-rel-chip is-jira t-num"
              :title="`关联 Jira 工单：${jk}`"
            >
              Jira：{{ jk }}
            </span>
          </div>

          <p class="note-card-excerpt">{{ noteExcerpt(note.content) }}</p>

          <div class="note-card-meta t-xs t-3">
            <span>作者：{{ note.author_name || store.personName(note.author) }}</span>
            <template v-if="note.updated_by && note.updated_by !== note.author">
              <span>·</span>
              <span>最后更新：{{ note.updated_by_name || store.personName(note.updated_by) }}</span>
            </template>
            <span>·</span>
            <span class="t-num">更新于 {{ formatDateTime(note.updated_at).slice(0, 16) }}</span>
            <span>·</span>
            <span class="t-num">v{{ note.version }}</span>
            <template v-if="noteAttachments(note).length > 0">
              <span>·</span>
              <span class="note-att-badge">
                <svg class="ico-clip" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                  <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                </svg>
                <span>{{ noteAttachments(note).length }} 个附件</span>
                <template v-if="noteImageCount(note) > 0">
                  （含 {{ noteImageCount(note) }} 图）
                </template>
              </span>
            </template>
          </div>
        </article>
      </div>

      <CompactPagination
        v-model:page="pager.page.value"
        v-model:page-size="pager.pageSize.value"
        :total="pager.total.value"
        :page-sizes="[10, 20, 50]"
        unit="条经验"
      />
    </template>

    <NoteExtractionModal
      v-if="canReadBoard && extractNote"
      :key="extractNote.id"
      :note="extractNote"
      :personal="personal"
      :can-bring="canCreateNote"
      :saving="saving"
      @bring="handleBringExtracted"
      @close="extractNoteId = null"
    />

    <!-- 详情 / 新建 / 编辑抽屉 -->
    <AppDrawer
      :open="drawerOpen"
      :title="drawerTitle"
      width="700px"
      @close="closeDrawer"
    >
      <!-- 详情态 -->
      <template v-if="drawerMode === 'view' && activeNote">
        <div class="note-detail-hd">
          <div class="flex items-center justify-between gap-2" style="flex-wrap: wrap">
            <div class="flex items-center gap-2" style="flex-wrap: wrap">
              <span v-if="activeNote.pinned" class="tag tag-warning note-pin-badge">置顶·必读</span>
              <span class="tag" :class="categoryMeta(activeNote.category).tagClass">
                {{ categoryMeta(activeNote.category).label }}
              </span>
              <button
                v-for="tag in noteTags(activeNote)"
                :key="`detail-tag-${tag}`"
                type="button"
                class="note-tag-chip is-clickable"
                @click="closeDrawer(); applyTagFilter(tag)"
              >
                #{{ tag }}
              </button>
            </div>
            <div class="flex items-center gap-2">
              <button
                type="button"
                class="fav-star-btn"
                :class="{ 'is-fav': activeNote.favorite }"
                :disabled="favoritingIds.has(activeNote.id)"
                @click="toggleFavorite(activeNote)"
              >
                {{ activeNote.favorite ? '★ 已收藏' : '☆ 收藏' }}
              </button>
              <button
                v-if="activeNote.can_edit"
                type="button"
                class="btn btn-sm"
                @click="openHistoryModal(activeNote)"
              >
                修改历史
              </button>
            </div>
          </div>

          <div class="note-detail-meta t-xs t-3">
            <span>作者：{{ activeNote.author_name || store.personName(activeNote.author) }}</span>
            <span>·</span>
            <span class="t-num">创建于 {{ formatDateTime(activeNote.created_at).slice(0, 16) }}</span>
            <span>·</span>
            <span class="t-num">
              更新于 {{ formatDateTime(activeNote.updated_at).slice(0, 16) }}
              <template v-if="activeNote.updated_by && activeNote.updated_by !== activeNote.author">
                （{{ activeNote.updated_by_name || store.personName(activeNote.updated_by) }}）
              </template>
            </span>
            <span>·</span>
            <span class="t-num">版本 v{{ activeNote.version }}</span>
          </div>

          <div v-if="hasNoteRelations(activeNote)" class="note-detail-links">
            <div v-if="noteEvents(activeNote).length" class="detail-link-group">
              <span class="detail-link-label">关联生产事件：</span>
              <span
                v-for="ev in noteEvents(activeNote)"
                :key="`d-ev-${ev.id}`"
                class="note-rel-chip is-event"
              >
                {{ ev.title }}
              </span>
            </div>
            <div v-if="noteRemediations(activeNote).length" class="detail-link-group">
              <span class="detail-link-label">关联整改待办：</span>
              <span
                v-for="rem in noteRemediations(activeNote)"
                :key="`d-rem-${rem.id}`"
                class="note-rel-chip is-remediation"
              >
                [{{ planLabel(rem.plan) }}] {{ rem.title }}
              </span>
            </div>
            <div v-if="noteJiraKeys(activeNote).length" class="detail-link-group">
              <span class="detail-link-label">关联 Jira 工单：</span>
              <span
                v-for="jk in noteJiraKeys(activeNote)"
                :key="`d-jira-${jk}`"
                class="note-rel-chip is-jira t-num"
              >
                {{ jk }}
              </span>
            </div>
          </div>
        </div>

        <div class="md-body">
          <template v-for="(block, bIdx) in renderedDetailBlocks" :key="bIdx">
            <h2 v-if="block.type === 'heading' && block.level === 2" class="md-h2">
              <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                <template v-else>{{ tok.text }}</template>
              </template>
            </h2>
            <h3 v-else-if="block.type === 'heading' && block.level === 3" class="md-h3">
              <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                <template v-else>{{ tok.text }}</template>
              </template>
            </h3>
            <h4 v-else-if="block.type === 'heading'" class="md-h4">
              <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                <template v-else>{{ tok.text }}</template>
              </template>
            </h4>
            <pre v-else-if="block.type === 'code'" class="md-code-block"><code>{{ block.code }}</code></pre>
            <ul v-else-if="block.type === 'ul'" class="md-list">
              <li v-for="(item, lIdx) in block.items" :key="lIdx">
                <template v-for="(tok, tIdx) in item" :key="tIdx">
                  <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                  <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                  <template v-else>{{ tok.text }}</template>
                </template>
              </li>
            </ul>
            <ol v-else-if="block.type === 'ol'" class="md-list md-ol">
              <li v-for="(item, lIdx) in block.items" :key="lIdx">
                <template v-for="(tok, tIdx) in item" :key="tIdx">
                  <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                  <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                  <template v-else>{{ tok.text }}</template>
                </template>
              </li>
            </ol>
            <blockquote v-else-if="block.type === 'blockquote'" class="md-quote">
              <p v-for="(qLine, qIdx) in block.lines" :key="qIdx">
                <template v-for="(tok, tIdx) in qLine" :key="tIdx">
                  <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                  <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                  <template v-else>{{ tok.text }}</template>
                </template>
              </p>
            </blockquote>
            <p v-else-if="block.type === 'paragraph'" class="md-p">
              <template v-for="(pLine, pIdx) in block.lines" :key="pIdx">
                <br v-if="pIdx > 0" />
                <template v-for="(tok, tIdx) in pLine" :key="tIdx">
                  <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                  <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                  <template v-else>{{ tok.text }}</template>
                </template>
              </template>
            </p>
          </template>
        </div>

        <!-- 详情态：图片与附件区 -->
        <div v-if="noteAttachments(activeNote).length > 0" class="att-section">
          <div class="att-section-hd">
            <span class="t-sm t-1" style="font-weight: 600">
              图片与附件（{{ noteAttachments(activeNote).length }}）
            </span>
          </div>

          <!-- 图片网格缩略预览 -->
          <div v-if="activeImageAttachments.length > 0" class="att-image-grid">
            <div v-for="att in activeImageAttachments" :key="att.id" class="att-image-card">
              <button
                type="button"
                class="att-image-thumb-btn"
                :aria-label="`放大预览图片 ${att.filename}`"
                @click="openLightbox(activeNote.id, att)"
              >
                <img
                  :src="api.noteAttachmentUrl(project.id, activeNote.id, att.id, true)"
                  :alt="att.filename"
                  loading="lazy"
                  class="att-image-thumb"
                />
              </button>
              <div class="att-image-foot">
                <div class="att-filename ellipsis" :title="att.filename">{{ att.filename }}</div>
                <div class="att-image-meta t-xs t-3">
                  <span class="t-num">{{ formatFileSize(att.size) }}</span>
                  <div class="flex items-center gap-2">
                    <a
                      class="link-btn"
                      :href="api.noteAttachmentUrl(project.id, activeNote.id, att.id, false)"
                      :download="att.filename"
                    >
                      下载
                    </a>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 非图片附件清单 -->
          <div v-if="activeFileAttachments.length > 0" class="att-file-list">
            <div v-for="att in activeFileAttachments" :key="att.id" class="att-file-row">
              <div class="att-file-info">
                <svg class="ico-clip att-file-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                  <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                </svg>
                <span class="att-file-name" :title="att.filename">{{ att.filename }}</span>
                <span class="t-xs t-3 t-num">{{ formatFileSize(att.size) }}</span>
              </div>
              <div class="att-file-actions">
                <a
                  class="btn btn-sm"
                  :href="api.noteAttachmentUrl(project.id, activeNote.id, att.id, false)"
                  :download="att.filename"
                >
                  下载
                </a>
              </div>
            </div>
          </div>
        </div>
      </template>

      <!-- 新建 / 编辑态 -->
      <template v-else>
        <div v-if="draftReadOnly" class="note-conflict-box mb-4" role="alert">
          当前账号已无发布或编辑权限。草稿暂时保留，可复制内容后关闭。
        </div>
        <!-- 409/404 冲突保留草稿提示框 -->
        <div v-if="drawerMode === 'edit' && activeNote && conflictActive" class="note-conflict-box mb-4" role="alert">
          <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
            <b class="t-sm">
              {{
                conflictDeleted
                  ? '该经验帖已被其他人删除（当前草稿已保留供复制）'
                  : conflictLatest && conflictLatest.version !== activeNote.version
                    ? `检测到更新版本 v${conflictLatest.version}（当前编辑基准 v${activeNote.version}），草稿已保留`
                    : '保存存在版本冲突：当前草稿已保留，请刷新最新版本后核对'
              }}
            </b>
            <div class="flex items-center gap-2" style="flex-wrap: wrap">
              <button
                type="button"
                class="btn btn-sm"
                :disabled="refreshingConflict || saving"
                @click="refreshLatestConflictNote(true)"
              >
                {{ refreshingConflict ? '刷新中…' : '刷新最新版本' }}
              </button>
              <button
                v-if="conflictLatest"
                type="button"
                class="btn btn-sm"
                :disabled="refreshingConflict || saving"
                @click="loadLatestOverwriteDraft"
              >
                加载最新版覆盖草稿
              </button>
              <button
                v-if="conflictLatest && conflictLatest.version !== activeNote.version"
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="refreshingConflict || saving"
                @click="rebaseDraftOnLatest"
              >
                按 v{{ conflictLatest.version }} 保留草稿继续
              </button>
            </div>
          </div>
          <div v-if="conflictLatest" class="note-conflict-preview t-xs">
            <div><span class="t-3">最新版标题：</span>{{ conflictLatest.title }}</div>
            <div>
              <span class="t-3">最新分类 / 置顶：</span>
              {{ categoryMeta(conflictLatest.category).label }} · {{ conflictLatest.pinned ? '已置顶' : '未置顶' }}
            </div>
            <div v-if="noteTags(conflictLatest).length">
              <span class="t-3">最新标签：</span>{{ noteTags(conflictLatest).join('、') }}
            </div>
            <div>
              <span class="t-3">最近更新：</span>
              {{ conflictLatest.updated_by_name || store.personName(conflictLatest.updated_by || conflictLatest.author) }}
              <span class="t-num">({{ formatDateTime(conflictLatest.updated_at).slice(0, 16) }})</span>
            </div>
          </div>
        </div>

        <form id="project-note-form" class="note-form" @submit.prevent="submitNote">
          <p class="t-xs t-2 mb-3">我的草稿仅保存标题和正文，仅本人可见。{{ drawerMode === 'edit' ? '点「保存修改」才会更新原文。' : '点「发布经验」才会公开到知识库。' }}</p>
          <div class="form-item">
            <div class="form-label-row">
              <label class="form-label" for="note-title-input">标题<span class="req">*</span></label>
              <span class="t-xs t-3 t-num">{{ form.title.length }} / {{ TITLE_MAX_LEN }}</span>
            </div>
            <input
              id="note-title-input"
              v-model="form.title"
              type="text"
              class="input"
              :maxlength="TITLE_MAX_LEN"
              placeholder="如：核心支付链路发布前检查清单 / Redis 慢查询排障记录"
              @input="form.error = ''"
            />
          </div>

          <div class="form-item">
            <label class="form-label">分类<span class="req">*</span></label>
            <div class="notes-category-pills" role="radiogroup" aria-label="经验分类">
              <button
                v-for="cat in CATEGORY_OPTIONS"
                :key="cat.value"
                type="button"
                class="pill-btn"
                :class="{ active: form.category === cat.value }"
                :aria-checked="form.category === cat.value"
                role="radio"
                @click="form.category = cat.value"
              >
                {{ cat.label }}
              </button>
            </div>
          </div>

          <div v-if="canTogglePinInForm" class="form-item">
            <label class="pin-switch-row">
              <input v-model="form.pinned" type="checkbox" />
              <span>在留言板置顶并标为必读</span>
            </label>
          </div>

          <!-- 自定义标签 -->
          <div class="form-item">
            <div class="form-label-row">
              <label class="form-label" for="note-tag-input">自定义标签</label>
              <span class="t-xs t-3 t-num">{{ form.tags.length }} / {{ TAG_MAX_COUNT }}（每个 ≤ {{ TAG_MAX_LEN }} 字）</span>
            </div>
            <div class="tag-input-shell">
              <span v-for="tag in form.tags" :key="`form-tag-${tag}`" class="note-tag-chip is-editable">
                #{{ tag }}
                <button
                  type="button"
                  class="chip-remove-btn"
                  :aria-label="`移除标签 ${tag}`"
                  @click="removeFormTag(tag)"
                >
                  ×
                </button>
              </span>
              <input
                v-if="form.tags.length < TAG_MAX_COUNT"
                id="note-tag-input"
                v-model="tagDraft"
                type="text"
                class="tag-inline-input"
                :maxlength="TAG_MAX_LEN + 2"
                placeholder="输入标签后按回车或逗号添加（如：MySQL、慢查询、回滚预案）"
                @keydown="onTagKeydown"
                @input="onTagInput"
                @blur="commitTagDraft"
              />
            </div>
            <div v-if="tagError" class="form-error show" role="alert">{{ tagError }}</div>
          </div>

          <!-- 关联生产事件、整改待办与 Jira 工单 -->
          <div class="form-item">
            <div class="relation-box">
              <div class="flex items-center justify-between gap-2" style="flex-wrap: wrap">
                <span class="t-sm t-1" style="font-weight: 600">关联事件、整改待办与 Jira 工单</span>
                <div class="flex items-center gap-2">
                  <span v-if="optionsLoading" class="t-xs t-3">正在加载候选项…</span>
                  <button
                    v-else
                    type="button"
                    class="link-btn"
                    @click="loadNoteOptions(true)"
                  >
                    刷新候选
                  </button>
                </div>
              </div>
              <div v-if="optionsError" class="t-xs t-error">{{ optionsError }}</div>
              <div v-if="missingLinks.length" class="relation-option-list" role="alert">
                <span class="t-xs t-error">以下关联已失效，点击移除后可保存。</span>
                <button
                  v-for="link in missingLinks"
                  :key="`${link.kind}-${link.id}`"
                  type="button"
                  class="relation-option-pill"
                  @click="link.kind === '事件' ? toggleEventSelection(link.id) : toggleRemediationSelection(link.id)"
                >
                  {{ link.kind }} #{{ link.id }} ×
                </button>
              </div>

              <!-- 关联生产事件 -->
              <div class="relation-group">
                <div class="relation-group-hd">
                  <span class="t-xs t-2" style="font-weight: 600">关联生产事件</span>
                  <span class="t-xs t-3 t-num">{{ form.eventIds.length }} / {{ LINK_MAX_COUNT }}</span>
                </div>
                <div v-if="mergedEventOptions.length > 0" class="relation-option-list">
                  <button
                    v-for="ev in mergedEventOptions"
                    :key="`opt-ev-${ev.id}`"
                    type="button"
                    class="relation-option-pill"
                    :class="{ active: form.eventIds.includes(ev.id) }"
                    :aria-pressed="form.eventIds.includes(ev.id)"
                    @click="toggleEventSelection(ev.id)"
                  >
                    <span class="rel-check">{{ form.eventIds.includes(ev.id) ? '✓' : '+' }}</span>
                    <span class="ellipsis">{{ ev.title }}</span>
                  </button>
                </div>
                <span v-else-if="!optionsLoading" class="t-xs t-3">
                  本项目暂无可关联的生产事件
                </span>
              </div>

              <!-- 关联整改待办 -->
              <div class="relation-group">
                <div class="relation-group-hd">
                  <span class="t-xs t-2" style="font-weight: 600">关联整改待办</span>
                  <span class="t-xs t-3 t-num">{{ form.remediationIds.length }} / {{ LINK_MAX_COUNT }}</span>
                </div>
                <div v-if="mergedRemediationOptions.length > 0" class="relation-option-list">
                  <button
                    v-for="rem in mergedRemediationOptions"
                    :key="`opt-rem-${rem.id}`"
                    type="button"
                    class="relation-option-pill"
                    :class="{ active: form.remediationIds.includes(rem.id) }"
                    :aria-pressed="form.remediationIds.includes(rem.id)"
                    @click="toggleRemediationSelection(rem.id)"
                  >
                    <span class="rel-check">{{ form.remediationIds.includes(rem.id) ? '✓' : '+' }}</span>
                    <span class="rel-plan-tag" :class="rem.plan === 'long' ? 'is-long' : 'is-short'">
                      {{ rem.plan === 'long' ? '长期' : '短期' }}
                    </span>
                    <span class="ellipsis">{{ rem.title }}</span>
                  </button>
                </div>
                <span v-else-if="!optionsLoading" class="t-xs t-3">
                  本项目暂无可关联的整改待办
                </span>
              </div>

              <!-- 关联 Jira 工单 -->
              <div class="relation-group">
                <div class="relation-group-hd">
                  <span class="t-xs t-2" style="font-weight: 600">关联 Jira 工单</span>
                  <span class="t-xs t-3 t-num">{{ form.jiraKeys.length }} / {{ LINK_MAX_COUNT }}</span>
                </div>

                <div v-if="mergedJiraCandidates.length > 0" class="relation-option-list">
                  <button
                    v-for="jk in mergedJiraCandidates"
                    :key="`opt-jira-${jk}`"
                    type="button"
                    class="relation-option-pill t-num"
                    :class="{ active: form.jiraKeys.includes(jk) }"
                    :aria-pressed="form.jiraKeys.includes(jk)"
                    @click="toggleJiraCandidate(jk)"
                  >
                    <span class="rel-check">{{ form.jiraKeys.includes(jk) ? '✓' : '+' }}</span>
                    <span>{{ jk }}</span>
                  </button>
                </div>
                <span v-else-if="!optionsLoading" class="t-xs t-3">
                  本项目暂无已关联的 Jira 工单候选
                </span>

                <div class="jira-manual-bar">
                  <input
                    v-model="jiraDraft"
                    type="text"
                    class="input jira-manual-input t-num"
                    maxlength="100"
                    :disabled="form.jiraKeys.length >= LINK_MAX_COUNT"
                    placeholder="输入单号匹配添加本项目已关联的 Jira 工单（不区分大小写），回车确认"
                    @keydown="onJiraKeydown"
                    @input="jiraError = ''"
                  />
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="!jiraDraft.trim() || form.jiraKeys.length >= LINK_MAX_COUNT"
                    @click="commitJiraDraft"
                  >
                    匹配添加
                  </button>
                </div>

                <div v-if="form.jiraKeys.length > 0" class="selected-jira-chips">
                  <span
                    v-for="jk in form.jiraKeys"
                    :key="`sel-jira-${jk}`"
                    class="note-rel-chip is-jira t-num"
                  >
                    {{ jk }}
                    <button
                      type="button"
                      class="chip-remove-btn"
                      :aria-label="`移除 Jira 单号 ${jk}`"
                      @click="removeFormJiraKey(jk)"
                    >
                      ×
                    </button>
                  </span>
                </div>
                <div v-if="jiraError" class="form-error show" role="alert">{{ jiraError }}</div>
              </div>
            </div>
          </div>

          <div v-if="drawerOpen && (drawerMode === 'edit' || drawerMode === 'create')" class="form-item">
            <AiWritingPanel
              scene="knowledge"
              :project-id="project.id"
              :note-id="drawerMode === 'edit' ? editingNote?.id : null"
              :draft-title="form.title"
              :draft-content="form.content"
              :context-ready="Boolean((drawerMode === 'edit' && editingNote?.id) || form.title.trim() || form.content.trim())"
              disabled-reason="请先填写标题或正文"
              compact
              title="AI 整理处理步骤"
              generate-label="提炼处理步骤"
              regenerate-label="重新提炼"
              :draft-busy="saving || personal?.busy"
              :apply-label="editorOpen ? '填入记录正文' : ''"
              @apply="onApplyKnowledgeDraft"
            >
              <template #draft-actions="{ doc, busy, verify }">
                <button type="button" class="btn btn-sm" :disabled="busy"
                  title="私存当前预览，保留下方表单的内容"
                  @click="personal?.savePreview(doc, project.id, verify)">保存为我的草稿</button>
              </template>
            </AiWritingPanel>
          </div>

          <div class="form-item">
            <div class="form-label-row">
              <div class="flex items-center gap-3">
                <label class="form-label" for="note-content-input" style="margin-bottom: 0">
                  正文<span class="req">*</span>
                </label>
                <div class="editor-mode-tabs">
                  <button
                    type="button"
                    class="mode-tab"
                    :class="{ active: !editorPreview }"
                    @click="editorPreview = false"
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    class="mode-tab"
                    :class="{ active: editorPreview }"
                    @click="editorPreview = true"
                  >
                    预览
                  </button>
                </div>
              </div>
              <span class="t-xs t-3 t-num">{{ form.content.length }} / {{ CONTENT_MAX_LEN }}</span>
            </div>

            <textarea
              v-if="!editorPreview"
              id="note-content-input"
              v-model="form.content"
              class="textarea note-content-textarea"
              rows="10"
              :maxlength="CONTENT_MAX_LEN"
              placeholder="支持基础 Markdown：&#10;# 标题 / ## 小节&#10;- 无序列表 / 1. 有序列表&#10;`行内代码` 与 ```代码块```&#10;**重点加粗**"
              @input="form.error = ''"
            />

            <div v-else class="note-preview-box md-body">
              <p v-if="!form.content.trim()" class="t-sm t-3" style="margin: 0">暂无正文内容可预览</p>
              <template v-else v-for="(block, bIdx) in renderedPreviewBlocks" :key="bIdx">
                <h2 v-if="block.type === 'heading' && block.level === 2" class="md-h2">
                  <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                    <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                    <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                    <template v-else>{{ tok.text }}</template>
                  </template>
                </h2>
                <h3 v-else-if="block.type === 'heading' && block.level === 3" class="md-h3">
                  <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                    <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                    <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                    <template v-else>{{ tok.text }}</template>
                  </template>
                </h3>
                <h4 v-else-if="block.type === 'heading'" class="md-h4">
                  <template v-for="(tok, tIdx) in block.tokens" :key="tIdx">
                    <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                    <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                    <template v-else>{{ tok.text }}</template>
                  </template>
                </h4>
                <pre v-else-if="block.type === 'code'" class="md-code-block"><code>{{ block.code }}</code></pre>
                <ul v-else-if="block.type === 'ul'" class="md-list">
                  <li v-for="(item, lIdx) in block.items" :key="lIdx">
                    <template v-for="(tok, tIdx) in item" :key="tIdx">
                      <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                      <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                      <template v-else>{{ tok.text }}</template>
                    </template>
                  </li>
                </ul>
                <ol v-else-if="block.type === 'ol'" class="md-list md-ol">
                  <li v-for="(item, lIdx) in block.items" :key="lIdx">
                    <template v-for="(tok, tIdx) in item" :key="tIdx">
                      <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                      <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                      <template v-else>{{ tok.text }}</template>
                    </template>
                  </li>
                </ol>
                <blockquote v-else-if="block.type === 'blockquote'" class="md-quote">
                  <p v-for="(qLine, qIdx) in block.lines" :key="qIdx">
                    <template v-for="(tok, tIdx) in qLine" :key="tIdx">
                      <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                      <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                      <template v-else>{{ tok.text }}</template>
                    </template>
                  </p>
                </blockquote>
                <p v-else-if="block.type === 'paragraph'" class="md-p">
                  <template v-for="(pLine, pIdx) in block.lines" :key="pIdx">
                    <br v-if="pIdx > 0" />
                    <template v-for="(tok, tIdx) in pLine" :key="tIdx">
                      <code v-if="tok.type === 'code'" class="md-inline-code">{{ tok.text }}</code>
                      <strong v-else-if="tok.type === 'strong'">{{ tok.text }}</strong>
                      <template v-else>{{ tok.text }}</template>
                    </template>
                  </template>
                </p>
              </template>
            </div>
          </div>

          <!-- 附件上传区 -->
          <div class="form-item" style="margin-bottom: 0">
            <div class="form-label-row">
              <span class="form-label">图片与附件</span>
              <span class="t-xs t-3 t-num">{{ currentTotalAttachmentCount }} / {{ MAX_ATTACHMENT_COUNT }}</span>
            </div>

            <div class="att-upload-bar">
              <input
                ref="fileInputRef"
                type="file"
                class="att-file-input-hidden"
                multiple
                :accept="ATTACHMENT_ACCEPT"
                @change="onFilesSelected"
              />
              <button
                type="button"
                class="btn btn-sm"
                :disabled="saving || uploadingAttachments || conflictDeleted || draftReadOnly || currentTotalAttachmentCount >= MAX_ATTACHMENT_COUNT"
                @click="triggerFilePicker"
              >
                + 上传图片 / 附件
              </button>
              <span class="t-xs t-3">
                保存后生效，单文件 ≤ 10MB，最多 {{ MAX_ATTACHMENT_COUNT }} 个（支持 PNG/JPG/GIF/WebP 与 PDF/Office/日志等）
              </span>
            </div>

            <p v-if="uploadProgressText" class="att-progress t-xs" role="status">
              {{ uploadProgressText }}
            </p>
            <div v-if="attachmentError" class="form-error show" role="alert">
              {{ attachmentError }}
            </div>

            <!-- 待保存的附件 -->
            <div v-if="pendingFiles.length > 0" class="att-editor-list">
              <div v-for="item in pendingFiles" :key="item.key" class="att-file-row">
                <div class="att-file-info">
                  <img
                    v-if="item.isImage && item.previewUrl"
                    :src="item.previewUrl"
                    :alt="item.name"
                    class="att-mini-thumb"
                  />
                  <svg v-else class="ico-clip att-file-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                    <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                  </svg>
                  <span class="att-file-name" :title="item.name">{{ item.name }}</span>
                  <span class="t-xs t-3 t-num">{{ formatFileSize(item.size) }}</span>
                  <span class="tag tag-default">保存后上传</span>
                </div>
                <button
                  type="button"
                  class="btn btn-text btn-sm t-error"
                  :disabled="saving || uploadingAttachments"
                  @click="removePendingFile(item.key)"
                >
                  移除
                </button>
              </div>
            </div>

            <!-- 保存后才移除已有附件 -->
            <div v-if="drawerMode === 'edit' && activeNote && noteAttachments(activeNote).length > 0" class="att-editor-list">
              <div v-for="att in noteAttachments(activeNote)" :key="att.id" class="att-file-row">
                <div class="att-file-info">
                  <button
                    v-if="att.is_image"
                    type="button"
                    class="att-mini-thumb-btn"
                    :aria-label="`预览 ${att.filename}`"
                    @click="openLightbox(activeNote.id, att)"
                  >
                    <img
                      :src="api.noteAttachmentUrl(project.id, activeNote.id, att.id, true)"
                      :alt="att.filename"
                      loading="lazy"
                      class="att-mini-thumb"
                    />
                  </button>
                  <svg v-else class="ico-clip att-file-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                    <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
                  </svg>
                  <span class="att-file-name" :title="att.filename">{{ att.filename }}</span>
                  <span class="t-xs t-3 t-num">{{ formatFileSize(att.size) }}</span>
                </div>
                <div class="att-file-actions">
                  <a
                    class="link-btn"
                    :href="api.noteAttachmentUrl(project.id, activeNote.id, att.id, false)"
                    :download="att.filename"
                  >
                    下载
                  </a>
                  <button
                    type="button"
                    class="link-btn t-error"
                    :disabled="saving || conflictDeleted || draftReadOnly"
                    @click="toggleAttachmentRemoval(att.id)"
                  >
                    {{ removedIds.has(att.id) ? '撤销移除' : '移除' }}
                  </button>
                </div>
              </div>
            </div>

            <div class="form-error" :class="{ show: Boolean(form.error) }" role="alert">
              {{ form.error }}
            </div>
          </div>
        </form>
      </template>

      <template #footer>
        <template v-if="drawerMode === 'view' && activeNote">
          <button type="button" class="btn" @click="closeDrawer">关闭</button>
          <button
            v-if="activeNote.can_delete"
            type="button"
            class="btn btn-danger"
            @click="askDeleteNote(activeNote)"
          >
            删除
          </button>
          <button
            v-if="activeNote.can_edit"
            type="button"
            class="btn btn-primary"
            @click="openEditDrawer(activeNote)"
          >
            编辑
          </button>
        </template>
        <template v-else>
          <button type="button" class="btn" :disabled="saving || personal?.busy || uploadingAttachments || refreshingConflict"
            @click="personal?.open()">我的草稿</button>
          <button type="button" class="btn" :disabled="saving || personal?.busy || uploadingAttachments || refreshingConflict"
            @click="savePrivateForm">{{ personal?.formLink ? '更新我的草稿' : '保存为我的草稿' }}</button>
          <button
            type="button"
            class="btn"
            :disabled="saving || personal?.busy || refreshingConflict || uploadingAttachments"
            @click="cancelEdit"
          >
            取消
          </button>
          <button
            type="submit"
            form="project-note-form"
            class="btn btn-primary"
            :disabled="saving || personal?.busy || refreshingConflict || uploadingAttachments || conflictDeleted || draftReadOnly"
          >
            {{
              uploadingAttachments
                ? '上传附件中…'
                : saving
                  ? '保存中…'
                  : drawerMode === 'edit'
                    ? '保存修改'
                    : '发布经验'
            }}
          </button>
        </template>
      </template>
    </AppDrawer>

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
          :key="`ver-${entry.version}`"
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
              <span class="t-num">{{ entry.at ? formatDateTime(entry.at).slice(0, 16) : '历史时间未记录' }}</span>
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
            <span v-for="t in entry.tags" :key="`ht-${t}`" class="note-tag-chip">#{{ t }}</span>
            <span v-for="eid in entry.event_ids" :key="`he-${eid}`" class="note-rel-chip is-event">
              {{ resolveEventLabel(eid) }}
            </span>
            <span v-for="rid in entry.remediation_ids" :key="`hr-${rid}`" class="note-rel-chip is-remediation">
              {{ resolveRemediationLabel(rid) }}
            </span>
            <span v-for="jk in entry.jira_keys" :key="`hj-${jk}`" class="note-rel-chip is-jira t-num">
              Jira：{{ jk }}
            </span>
            <span v-if="entry.attachments_known === false" class="note-att-badge t-xs t-3">
              <svg class="ico-clip" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
                <path d="M13.5 7.5l-5.8 5.8a3.2 3.2 0 01-4.5-4.5l6.1-6.1a2.1 2.1 0 013 3l-6 6a1.1 1.1 0 01-1.5-1.5l5.4-5.4" />
              </svg>
              <span>历史审计未记录附件名称</span>
            </span>
            <template v-else>
              <span v-for="fn in entry.attachments" :key="`ha-${fn}`" class="note-att-badge t-xs">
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

    <!-- 项目交接资料汇总弹窗 -->
    <AppModal
      :open="handoverModal.open"
      :title="`项目交接资料汇总 · ${handoverModal.data?.project_name || project.name}`"
      width="820px"
      @close="closeHandoverModal"
    >
      <div v-if="handoverModal.loading" class="empty">正在汇总本项目核心交接经验与关联资料…</div>
      <div v-else-if="handoverModal.error" class="form-error show" role="alert">
        {{ handoverModal.error }}
      </div>
      <template v-else-if="handoverModal.data">
        <div :class="{ 'handover-ai-bar': !handoverModal.readingBrief }">
          <span v-if="!handoverModal.readingBrief" class="t-sm t-2">从必读经验、项目风险和未完成事项中提炼接手要点。</span>
          <AiSummaryTrigger
            v-if="canReadBoard"
            scene="handover"
            button-label="提炼交接要点"
            :project-id="project.id"
            :context-ready="handoverModal.open && handoverModal.data.project_id === project.id"
            embedded
            @visibility="handoverModal.readingBrief = $event"
            @navigate="closeHandoverModal"
          />
        </div>
        <div v-if="!handoverModal.readingBrief" class="handover-body">
          <div class="handover-summary-grid">
            <div class="handover-info-card">
              <div class="handover-info-row">
                <span class="t-xs t-3">汇报人：</span>
                <b class="t-sm t-1">{{ handoverModal.data.reporter_name || handoverModal.data.reporter || '—' }}</b>
              </div>
              <div class="handover-info-row">
                <span class="t-xs t-3">跟进成员：</span>
                <span class="t-sm t-1">
                  {{ handoverModal.data.followers.length ? handoverModal.data.followers.join('、') : '暂未分配' }}
                </span>
              </div>
              <div class="handover-info-row">
                <span class="t-xs t-3">当前风险：</span>
                <span class="t-sm" :class="handoverModal.data.risk ? 't-error' : 't-2'">
                  {{ handoverModal.data.risk || '暂未填写' }}
                </span>
              </div>
            </div>

            <div class="handover-stats-row">
              <div class="handover-stat-pill">
                <span class="t-xs t-3">经验条目</span>
                <b class="t-num t-primary">{{ handoverModal.data.counts.notes }}</b>
              </div>
              <div class="handover-stat-pill">
                <span class="t-xs t-3">置顶必读</span>
                <b class="t-num">{{ handoverModal.data.counts.pinned }}</b>
              </div>
              <div class="handover-stat-pill">
                <span class="t-xs t-3">资料附件</span>
                <b class="t-num">{{ handoverModal.data.counts.attachments }}</b>
              </div>
            </div>
          </div>

          <div v-if="handoverModal.data.items.length > 0" class="handover-items-section">
            <div class="t-xs t-2" style="font-weight: 600">
              核心经验目录（按交接必读与置顶优先级排序，点击可打开详情）：
            </div>
            <div class="handover-items-list">
              <button
                v-for="(item, idx) in handoverModal.data.items"
                :key="`ho-${item.id}`"
                type="button"
                class="handover-item-row"
                @click="openHandoverNote(item)"
              >
                <div class="flex items-center gap-2" style="min-width: 0; flex-wrap: wrap">
                  <span class="t-xs t-3 t-num">{{ idx + 1 }}.</span>
                  <span v-if="item.pinned" class="tag tag-warning">置顶</span>
                  <span class="tag" :class="categoryMeta(item.category).tagClass">
                    {{ categoryMeta(item.category).label }}
                  </span>
                  <span class="handover-item-title">{{ item.title }}</span>
                </div>
                <div class="flex items-center gap-1" style="flex-shrink: 0">
                  <span v-if="noteTags(item).length" class="t-xs t-3 t-num">{{ noteTags(item).length }} 标签</span>
                  <span v-if="noteAttachments(item).length" class="t-xs t-3 t-num">
                    · 附件 {{ noteAttachments(item).length }}
                  </span>
                </div>
              </button>
            </div>
          </div>

          <div class="handover-text-section">
            <div class="t-xs t-2" style="font-weight: 600">交接汇总全文预览：</div>
            <pre class="handover-text-box">{{ handoverModal.data.text }}</pre>
          </div>
        </div>
      </template>

      <template #footer>
        <button type="button" class="btn" @click="closeHandoverModal">关闭</button>
        <button
          v-if="!handoverModal.readingBrief"
          type="button"
          class="btn btn-file-export"
          :disabled="!handoverModal.data"
          @click="exportHandoverMarkdown"
        >
          导出 .md 交接文档
        </button>
        <button
          v-if="!handoverModal.readingBrief"
          type="button"
          class="btn btn-primary"
          :disabled="!handoverModal.data?.text"
          @click="copyHandoverText"
        >
          一键复制全文
        </button>
      </template>
    </AppModal>

    <!-- 图片原图放大灯箱弹窗 -->
    <AppModal
      :open="!!lightboxAttachment"
      :title="lightboxAttachment?.item.filename || '图片预览'"
      width="860px"
      @close="closeLightbox"
    >
      <div v-if="lightboxAttachment" class="lightbox-body">
        <img
          :src="api.noteAttachmentUrl(project.id, lightboxAttachment.noteId, lightboxAttachment.item.id, true)"
          :alt="lightboxAttachment.item.filename"
          class="lightbox-img"
        />
        <div class="lightbox-meta t-xs t-3">
          <span>{{ lightboxAttachment.item.filename }}</span>
          <span>·</span>
          <span class="t-num">{{ formatFileSize(lightboxAttachment.item.size) }}</span>
          <template v-if="lightboxAttachment.item.uploader_name || lightboxAttachment.item.uploader">
            <span>·</span>
            <span>上传人：{{ lightboxAttachment.item.uploader_name || store.personName(lightboxAttachment.item.uploader) }}</span>
          </template>
        </div>
      </div>
      <template #footer>
        <button type="button" class="btn" @click="closeLightbox">关闭</button>
        <a
          v-if="lightboxAttachment"
          class="btn btn-primary"
          :href="api.noteAttachmentUrl(project.id, lightboxAttachment.noteId, lightboxAttachment.item.id, false)"
          :download="lightboxAttachment.item.filename"
        >
          下载原图
        </a>
      </template>
    </AppModal>

    <!-- 删除经验帖二次确认弹窗 -->
    <AppModal
      :open="deleteModal.open"
      title="删除经验帖"
      width="460px"
      :dismissible="!deleteModal.busy && !deleteModal.refreshing"
      @close="closeDeleteModal"
    >
      <p style="margin: 0 0 8px">
        确认删除经验帖「<b>{{ deleteModal.note?.title }}</b>」？删除后将不再显示在项目留言板、经验知识库与项目导出中。
      </p>
      <p v-if="deleteModal.notice" class="note-conflict-notice" role="status">{{ deleteModal.notice }}</p>
      <div v-if="deleteModal.error" class="form-error show note-modal-error" role="alert">
        <span>{{ deleteModal.error }}</span>
        <button
          v-if="deleteModal.conflict"
          type="button"
          class="btn btn-sm"
          :disabled="deleteModal.busy || deleteModal.refreshing"
          @click="refreshDeleteConflict"
        >
          {{ deleteModal.refreshing ? '刷新中…' : '刷新最新版本' }}
        </button>
      </div>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="deleteModal.busy || deleteModal.refreshing"
          @click="closeDeleteModal"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="deleteModal.busy || deleteModal.refreshing || deleteModal.conflict"
          @click="confirmDeleteNote"
        >
          {{ deleteModal.busy ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.notes-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.notes-toolbar {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.notes-toolbar-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.notes-filter-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.notes-search-form {
  flex: 1 1 180px;
  min-width: 150px;
  max-width: 240px;
}

.notes-search-input {
  width: 100%;
}

.notes-tag-filter-form {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  max-width: 100%;
  gap: 6px;
}

.notes-tag-filter-input {
  width: 124px;
  min-height: var(--ctl-sm);
  height: var(--ctl-sm);
  font-size: var(--fs-xs);
  padding: 0 var(--sp-2);
}

.tag-clear-chip {
  display: inline-flex;
  overflow-wrap: anywhere;
  max-width: 100%;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--primary);
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
}

.notes-quick-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 4px;
  border-top: 1px dashed var(--border-2);
}

.notes-category-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.pill-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 4px 11px;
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

.pill-pin-toggle.active,
.pill-fav-toggle.active {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
}

.notes-state-panel {
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.notes-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-3);
  transition: opacity 0.15s ease;
}

.notes-list.is-filtering {
  opacity: 0.65;
}

.note-card {
  display: flex;
  min-width: 0;
  overflow-wrap: anywhere;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.note-card:hover {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-2);
}

.note-card:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.note-card.is-pinned {
  border-left: 3px solid var(--warning);
  background: linear-gradient(90deg, var(--warning-bg) 0%, var(--bg-card) 12%);
}

.note-card.is-highlighted {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
}

.note-card-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.note-card-badges {
  display: flex;
  flex: 1 1 17rem;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  min-width: 0;
}

.note-pin-badge {
  font-weight: 600;
}

.note-card-title {
  margin: 0;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  line-height: var(--lh-tight);
  overflow-wrap: anywhere;
}

.note-card-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  max-width: 100%;
}

.note-card-actions > button {
  white-space: nowrap;
}

@media (max-width: 640px) {
  .note-card-actions {
    flex-basis: 100%;
    column-gap: var(--sp-3);
  }
  .note-card-actions > button {
    min-height: var(--ctl-sm);
  }
}

.fav-star-btn {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.fav-star-btn:hover:not(:disabled) {
  border-color: var(--warning-border);
  color: var(--warning-text);
  background: var(--warning-bg);
}

.fav-star-btn.is-fav {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-weight: 600;
}

.fav-star-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.note-card-relations {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.note-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  line-height: 1.3;
}

.note-tag-chip.is-clickable {
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.note-tag-chip.is-clickable:hover,
.note-tag-chip.active {
  background: var(--primary);
  border-color: var(--primary);
  color: var(--bg-card);
}

.note-rel-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: min(280px, 100%);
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
}

.note-rel-chip.is-event {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.note-rel-chip.is-remediation {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.note-rel-chip.is-jira {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}

.chip-remove-btn {
  border: none;
  background: transparent;
  color: currentColor;
  font-size: var(--fs-sm);
  line-height: 1;
  cursor: pointer;
  padding: 0 1px;
  opacity: 0.8;
}

.chip-remove-btn:hover {
  opacity: 1;
}

.note-card-excerpt {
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

.note-card-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.note-att-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: var(--radius-full);
  background: var(--bg-hover);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-weight: 500;
}

.ico-clip {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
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

.note-detail-hd {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding-bottom: var(--sp-3);
  margin-bottom: var(--sp-4);
  border-bottom: 1px solid var(--border-2);
}

.note-detail-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.note-detail-links {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-hover);
  border: 1px solid var(--border);
}

.detail-link-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.detail-link-label {
  font-size: var(--fs-xs);
  color: var(--text-3);
  font-weight: 600;
}

/* 自定义标签与关联输入 */
.tag-input-shell {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-height: var(--ctl-md);
  padding: 4px var(--sp-2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.tag-input-shell:focus-within {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
}

.tag-inline-input {
  flex: 1;
  min-width: 180px;
  border: none;
  outline: none;
  background: transparent;
  font-size: var(--fs-sm);
  padding: 2px 4px;
}

.relation-box {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
}

.relation-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.relation-group-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.relation-option-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 120px;
  overflow-y: auto;
}

.relation-option-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.relation-option-pill:hover {
  border-color: var(--primary-border);
  color: var(--primary);
}

.relation-option-pill.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}

.rel-check {
  font-weight: 700;
  flex-shrink: 0;
}

.rel-plan-tag {
  padding: 0 5px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  flex-shrink: 0;
}

.rel-plan-tag.is-short {
  background: var(--warning-bg);
  color: var(--warning-text);
}

.rel-plan-tag.is-long {
  background: var(--info-bg);
  color: var(--info-text);
}

.jira-manual-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.jira-manual-input {
  flex: 1;
  min-height: var(--ctl-sm);
  height: var(--ctl-sm);
  font-size: var(--fs-xs);
}

.selected-jira-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

/* 修改历史弹窗 */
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

/* 项目交接汇总弹窗 */
.handover-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.handover-summary-grid {
  display: flex;
  align-items: stretch;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
}

.handover-info-card {
  flex: 1;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
}

.handover-info-row {
  display: flex;
  align-items: baseline;
  gap: var(--sp-1);
}

.handover-stats-row {
  display: flex;
  align-items: stretch;
  gap: var(--sp-2);
}

.handover-stat-pill {
  min-width: 84px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius);
  background: var(--primary-bg);
}

.handover-stat-pill b {
  font-size: var(--fs-h3);
}

.handover-items-section,
.handover-text-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.handover-items-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 180px;
  overflow-y: auto;
}

.handover-item-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: 6px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.handover-item-row:hover {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}

.handover-item-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.handover-text-box {
  margin: 0;
  padding: var(--sp-3);
  max-height: 26vh;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
  font-family: var(--font-sans);
  font-size: var(--fs-xs);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* Markdown 正文样式 */
.md-body {
  color: var(--text-1);
  font-size: var(--fs-body);
  line-height: 1.7;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.md-h2 {
  margin: var(--sp-4) 0 var(--sp-2);
  font-size: var(--fs-h3);
  font-weight: 600;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--border-2);
}

.md-h3 {
  margin: var(--sp-3) 0 var(--sp-2);
  font-size: var(--fs-body);
  font-weight: 600;
}

.md-h4 {
  margin: var(--sp-3) 0 var(--sp-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.md-body > :first-child {
  margin-top: 0;
}

.md-p {
  margin: 0 0 var(--sp-3);
}

.md-list {
  margin: 0 0 var(--sp-3);
  padding-left: 1.4em;
}

.md-list li {
  margin-bottom: 4px;
}

.md-quote {
  margin: 0 0 var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--primary-border);
  background: var(--bg-hover);
  color: var(--text-2);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
}

.md-quote p {
  margin: 0;
}

.md-inline-code {
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-hover);
  border: 1px solid var(--border);
  font-family: var(--font-num);
  font-size: 0.9em;
  color: var(--text-1);
}

.md-code-block {
  margin: 0 0 var(--sp-3);
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-hover);
  border: 1px solid var(--border);
  font-family: var(--font-num);
  font-size: var(--fs-sm);
  line-height: 1.55;
  overflow-x: auto;
  white-space: pre;
}

/* 附件区样式 */
.att-section {
  margin-top: var(--sp-5);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--border-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.att-section-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.att-image-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
  gap: var(--sp-3);
}

.att-image-card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-card);
}

.att-image-thumb-btn {
  display: block;
  padding: 0;
  border: none;
  background: var(--bg-hover);
  cursor: zoom-in;
  aspect-ratio: 16 / 10;
  overflow: hidden;
}

@supports not (aspect-ratio: 16 / 10) {
  .att-image-thumb-btn {
    height: 140px;
  }
}

.att-image-thumb-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -2px;
}

.att-image-thumb {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.att-image-foot {
  padding: var(--sp-2);
  display: flex;
  flex-direction: column;
  gap: 4px;
  border-top: 1px solid var(--border-2);
}

.att-filename {
  font-size: var(--fs-xs);
  color: var(--text-1);
  font-weight: 500;
}

.att-image-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.att-file-list,
.att-editor-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.att-editor-list {
  margin-top: var(--sp-2);
}

.att-file-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
}

.att-file-info {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.att-file-name {
  font-size: var(--fs-sm);
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.att-file-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.att-file-input-hidden {
  display: none;
}

.att-upload-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.att-progress {
  margin: 6px 0 0;
  color: var(--primary);
}

.att-mini-thumb-btn {
  padding: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  cursor: zoom-in;
  overflow: hidden;
  flex-shrink: 0;
}

.att-mini-thumb {
  width: 36px;
  height: 28px;
  object-fit: cover;
  display: block;
  border-radius: var(--radius-sm);
  flex-shrink: 0;
}

.att-file-icon {
  flex-shrink: 0;
}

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

.note-form {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.form-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: 6px;
}

.form-label-row .form-label {
  margin-bottom: 0;
}

.pin-switch-row {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-1);
  cursor: pointer;
}

.editor-mode-tabs {
  display: inline-flex;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  overflow: hidden;
}

.mode-tab {
  padding: 2px 10px;
  border: none;
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.mode-tab.active {
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}

.note-content-textarea {
  font-family: var(--font-sans);
  line-height: 1.65;
  min-height: 190px;
}

.note-preview-box {
  min-height: 190px;
  max-height: 440px;
  overflow-y: auto;
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.note-conflict-box {
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--text-1);
}

.note-conflict-preview {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--warning-border);
}

.note-conflict-notice {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--text-1);
  padding: 8px 10px;
  border-radius: var(--radius);
  font-size: var(--fs-xs);
  margin: 8px 0 0;
}

.note-modal-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}

.handover-ai-bar {
  display: flex;
  margin-bottom: var(--sp-3);
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
}
</style>
