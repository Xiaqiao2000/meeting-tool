<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import AppDrawer from '@/components/AppDrawer.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { ApiError, api } from '@/api/client'
import type { Project, ProjectNote, ProjectNoteAttachment, ProjectNoteCategory } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'

const TITLE_MAX_LEN = 80
const CONTENT_MAX_LEN = 10000
const MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
const MAX_ATTACHMENT_COUNT = 10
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

// List & Filter state
const loading = ref(true)
const filtering = ref(false)
const loadError = ref('')
const notes = ref<ProjectNote[]>([])
const pager = useClientPagination(notes, 10)

const searchQuery = ref('')
const selectedCategory = ref<ProjectNoteCategory | ''>('')
const pinnedOnly = ref(false)
const highlightedNoteId = ref<number | null>(null)
const handledInitialNoteId = ref<number | null>(null)

let listReqSeq = 0
let searchTimer: ReturnType<typeof setTimeout> | null = null

const canCreateNote = computed(() => {
  const uid = store.state.user?.id
  if (!uid || store.isPending.value) return false
  return (
    store.isManager.value ||
    store.canManageProject(props.project) ||
    (props.project.followers || []).includes(uid)
  )
})

const canPinOnCreate = computed(() => {
  if (!store.state.user || store.isPending.value) return false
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

const form = reactive({
  title: '',
  category: 'troubleshooting' as ProjectNoteCategory,
  pinned: false,
  content: '',
  error: ''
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
    return Boolean(
      activeNote.value.can_pin ||
        store.isManager.value ||
        store.isProjectReporter(props.project)
    )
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

    const paraLines: MdInline[][] = []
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
  return Boolean(searchQuery.value.trim() || selectedCategory.value || pinnedOnly.value)
}

async function loadNotes(mode: 'initial' | 'filter' | 'silent' = 'initial') {
  const pid = props.project?.id
  if (!pid || Number.isNaN(pid)) return
  const seq = ++listReqSeq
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
      pinned: pinnedOnly.value ? 1 : undefined
    })
    if (seq !== listReqSeq) return
    notes.value = Array.isArray(list) ? list : []
    loadError.value = ''

    if (drawerOpen.value && activeNote.value) {
      const updated = notes.value.find((n) => n.id === activeNote.value?.id)
      if (updated) {
        if (drawerMode.value === 'view') {
          activeNote.value = updated
        }
      }
    }

    applyInitialNoteFocus()
  } catch (err) {
    if (seq !== listReqSeq) return
    if (mode !== 'silent') {
      loadError.value = err instanceof Error ? err.message : '加载项目留言板失败'
      store.notifyError(err, '加载项目留言板失败')
    }
  } finally {
    if (seq === listReqSeq) {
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

function togglePinnedOnly() {
  pinnedOnly.value = !pinnedOnly.value
  pager.resetPage()
  void loadNotes('filter')
}

function resetFilters() {
  searchQuery.value = ''
  selectedCategory.value = ''
  pinnedOnly.value = false
  pager.resetPage()
  void loadNotes('filter')
}

function resetConflictState() {
  conflictActive.value = false
  conflictLatest.value = null
  conflictDeleted.value = false
}

function openViewDrawer(note: ProjectNote) {
  activeNote.value = note
  drawerMode.value = 'view'
  editorPreview.value = false
  clearPendingFiles()
  resetConflictState()
  form.error = ''
  drawerOpen.value = true
}

function openCreateDrawer() {
  if (!canCreateNote.value) {
    store.toast('仅项目参与成员或管理员可新建项目经验', 'error')
    return
  }
  activeNote.value = null
  drawerMode.value = 'create'
  editorPreview.value = false
  clearPendingFiles()
  resetConflictState()
  form.title = ''
  form.category = selectedCategory.value || 'troubleshooting'
  form.pinned = false
  form.content = ''
  form.error = ''
  drawerOpen.value = true
}

function openEditDrawer(note: ProjectNote) {
  if (!note.can_edit) {
    store.toast('当前账号无权编辑该经验帖', 'error')
    return
  }
  activeNote.value = note
  drawerMode.value = 'edit'
  editorPreview.value = false
  clearPendingFiles()
  resetConflictState()
  form.title = note.title || ''
  form.category = (note.category || 'other') as ProjectNoteCategory
  form.pinned = Boolean(note.pinned)
  form.content = note.content || ''
  form.error = ''
  drawerOpen.value = true
}

function closeDrawer() {
  if (saving.value || refreshingConflict.value || uploadingAttachments.value) return
  drawerOpen.value = false
  clearPendingFiles()
  resetConflictState()
}

async function refreshLatestConflictNote(showToast = false) {
  const target = activeNote.value
  const pid = props.project?.id
  if (!target || !pid || refreshingConflict.value) return
  refreshingConflict.value = true
  try {
    const list = await api.listProjectNotes(pid)
    if (activeNote.value?.id !== target.id || props.project?.id !== pid) return
    const latest = (Array.isArray(list) ? list : []).find((n) => n.id === target.id) || null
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
    if (showToast) {
      store.notifyError(err, '刷新最新版本失败')
    }
  } finally {
    refreshingConflict.value = false
  }
}

function rebaseDraftOnLatest() {
  if (!conflictLatest.value) return
  activeNote.value = conflictLatest.value
  const ids = new Set(noteAttachments(activeNote.value).map(a => a.id))
  removedIds.value = new Set([...removedIds.value].filter(id => ids.has(id)))
  resetConflictState()
  form.error = ''
  store.toast(`已切换至最新版本基准（v${activeNote.value.version}），当前草稿已保留`, 'success')
}

function loadLatestOverwriteDraft() {
  if (!conflictLatest.value) return
  const latest = conflictLatest.value
  activeNote.value = latest
  clearPendingFiles()
  form.title = latest.title || ''
  form.category = (latest.category || 'other') as ProjectNoteCategory
  form.pinned = Boolean(latest.pinned)
  form.content = latest.content || ''
  form.error = ''
  resetConflictState()
  store.toast('已加载服务端最新内容', 'info')
}

async function submitNote() {
  if (saving.value || refreshingConflict.value || uploadingAttachments.value || conflictDeleted.value) return
  if (currentTotalAttachmentCount.value > MAX_ATTACHMENT_COUNT) {
    attachmentError.value = '单条留言最多上传 10 个附件'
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

  form.error = ''
  attachmentError.value = ''
  saving.value = true
  try {
    const editing = drawerMode.value === 'edit' ? activeNote.value : null
    const payload = {
      title,
      category: form.category,
      content,
      ...((editing ? editing.can_pin : canPinOnCreate.value) ? { pinned: form.pinned } : {})
    }
    let saved: ProjectNote
    if (pendingFiles.value.length || removedIds.value.size) {
      uploadingAttachments.value = true
      uploadProgressText.value = '正在保存正文与附件…'
      saved = await api.saveProjectNoteWithAttachments(
        props.project.id,
        { ...payload, ...(editing ? { id: editing.id, version: editing.version } : {}) },
        pendingFiles.value.map(item => item.file),
        [...removedIds.value]
      )
    } else if (editing) {
      saved = await api.updateProjectNote(props.project.id, editing.id, { ...payload, version: editing.version })
    } else {
      saved = await api.createProjectNote(props.project.id, payload)
    }
    clearPendingFiles()
    store.toast(editing ? '经验帖已更新' : '经验帖已发布', 'success')
    activeNote.value = saved
    drawerMode.value = 'view'
    editorPreview.value = false
    resetConflictState()
    store.emitLiveSync('project', { projectId: props.project.id })
    await loadNotes('silent')
  } catch (err) {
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
      await Promise.all([loadNotes('silent'), refreshLatestConflictNote(false)])
    } else {
      form.error = err instanceof Error ? err.message : '保存失败，请重试'
      store.notifyError(err, drawerMode.value === 'edit' ? '更新经验帖失败' : '发布经验帖失败')
    }
  } finally {
    uploadingAttachments.value = false
    uploadProgressText.value = ''
    saving.value = false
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
  deleteModal.refreshing = true
  deleteModal.error = ''
  deleteModal.notice = ''
  try {
    const list = await api.listProjectNotes(props.project.id)
    const latest = (Array.isArray(list) ? list : []).find((n) => n.id === target.id) || null
    void loadNotes('silent')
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
    deleteModal.error = err instanceof Error ? err.message : '刷新最新版本失败'
  } finally {
    deleteModal.refreshing = false
  }
}

async function confirmDeleteNote() {
  const target = deleteModal.note
  if (!target || deleteModal.busy || deleteModal.refreshing) return
  deleteModal.busy = true
  deleteModal.error = ''
  deleteModal.notice = ''
  deleteModal.conflict = false
  try {
    await api.deleteProjectNote(props.project.id, target.id, target.version)
    deleteModal.open = false
    deleteModal.note = null
    if (activeNote.value?.id === target.id) {
      drawerOpen.value = false
      activeNote.value = null
    }
    store.toast('经验帖已删除', 'success')
    store.emitLiveSync('project', { projectId: props.project.id })
    await loadNotes('silent')
  } catch (err) {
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
    deleteModal.busy = false
  }
}

watch(
  () => props.project.id,
  () => {
    if (searchTimer) {
      clearTimeout(searchTimer)
      searchTimer = null
    }
    searchQuery.value = ''
    selectedCategory.value = ''
    pinnedOnly.value = false
    highlightedNoteId.value = null
    handledInitialNoteId.value = null
    drawerOpen.value = false
    activeNote.value = null
    lightboxAttachment.value = null
    clearPendingFiles()
    resetConflictState()
    deleteModal.open = false
    deleteModal.note = null
    pager.resetPage()
    void loadNotes('initial')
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
  offSync = store.onLiveSync((ev) => {
    if (
      ev.kind === 'project' &&
      (!ev.projectId || Number(ev.projectId) === Number(props.project.id))
    ) {
      void loadNotes('silent')
    }
  })
})

onBeforeUnmount(() => {
  ++listReqSeq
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
          <span class="t-body t-1" style="font-weight: 600">项目留言板</span>
          <span v-if="!loading && !loadError" class="t-xs t-3">
            共 <span class="t-num">{{ notes.length }}</span> 条经验
          </span>
          <span class="t-xs t-3">· 沉淀架构链路、发布变更、排障经验与新人交接要点，支持附图与文档，所有成员可查阅</span>
        </div>
        <div class="flex items-center gap-2">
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
            placeholder="搜索标题或正文关键词…"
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
      <p v-else>该项目暂无经验沉淀</p>
      <p v-if="!hasActiveFilters() && !canCreateNote" class="t-xs t-3 mb-0">
        项目参与成员、SRE 或系统管理员可在此发布运维与交接经验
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
              <button type="button" class="link-btn" @click="openViewDrawer(note)">查看全文</button>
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

          <p class="note-card-excerpt">{{ noteExcerpt(note.content) }}</p>

          <div class="note-card-meta t-xs t-3">
            <span>作者：{{ note.author_name || store.personName(note.author) }}</span>
            <template v-if="note.updated_by && note.updated_by !== note.author">
              <span>·</span>
              <span>最后更新：{{ note.updated_by_name || store.personName(note.updated_by) }}</span>
            </template>
            <span>·</span>
            <span class="t-num">更新于 {{ formatDateTime(note.updated_at).slice(0, 16) }}</span>
            <template v-if="noteAttachments(note).length > 0">
              <span>·</span>
              <span class="note-att-badge">
                📎 {{ noteAttachments(note).length }} 个附件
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

    <!-- 详情 / 新建 / 编辑抽屉 -->
    <AppDrawer
      :open="drawerOpen"
      :title="drawerTitle"
      width="680px"
      @close="closeDrawer"
    >
      <!-- 详情态 -->
      <template v-if="drawerMode === 'view' && activeNote">
        <div class="note-detail-hd">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <span v-if="activeNote.pinned" class="tag tag-warning note-pin-badge">置顶·必读</span>
            <span class="tag" :class="categoryMeta(activeNote.category).tagClass">
              {{ categoryMeta(activeNote.category).label }}
            </span>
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
                <span class="att-file-name" :title="att.filename">📎 {{ att.filename }}</span>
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
            <div>
              <span class="t-3">最近更新：</span>
              {{ conflictLatest.updated_by_name || store.personName(conflictLatest.updated_by || conflictLatest.author) }}
              <span class="t-num">({{ formatDateTime(conflictLatest.updated_at).slice(0, 16) }})</span>
            </div>
          </div>
        </div>

        <form id="project-note-form" class="note-form" @submit.prevent="submitNote">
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
              <span>置顶为「置顶·必读」</span>
              <span class="t-xs t-3">（置顶经验将固定展示在留言板最上方）</span>
            </label>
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
                :disabled="saving || uploadingAttachments || conflictDeleted || currentTotalAttachmentCount >= MAX_ATTACHMENT_COUNT"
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
                  <span v-else class="att-file-icon">📎</span>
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
                  <span v-else class="att-file-icon">📎</span>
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
                    :disabled="saving || conflictDeleted"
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
          <button
            type="button"
            class="btn"
            :disabled="saving || refreshingConflict || uploadingAttachments"
            @click="drawerMode === 'edit' && activeNote && !conflictDeleted ? (drawerMode = 'view', clearPendingFiles(), resetConflictState()) : closeDrawer()"
          >
            取消
          </button>
          <button
            type="submit"
            form="project-note-form"
            class="btn btn-primary"
            :disabled="saving || refreshingConflict || uploadingAttachments || conflictDeleted"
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
        确认删除经验帖「<b>{{ deleteModal.note?.title }}</b>」？删除后将不再显示在项目留言板与项目导出中。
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
  gap: var(--sp-4);
}

.notes-toolbar {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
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
  gap: var(--sp-3);
}

.notes-filter-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.notes-search-form {
  flex: 0 1 240px;
  min-width: 180px;
}

.notes-search-input {
  width: 100%;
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
  padding: 4px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.4;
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

.pill-pin-toggle.active {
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
  gap: var(--sp-3);
  transition: opacity 0.15s ease;
}

.notes-list.is-filtering {
  opacity: 0.65;
}

.note-card {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4);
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
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.note-card-badges {
  display: flex;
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
  gap: var(--sp-3);
  flex-shrink: 0;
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
  padding: 1px 8px;
  border-radius: var(--radius-full);
  background: var(--bg-hover);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-weight: 500;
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
  min-height: 210px;
}

.note-preview-box {
  min-height: 210px;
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
</style>
