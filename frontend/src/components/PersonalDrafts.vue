<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, ApiError } from '@/api/client'
import type { Project, WritingGenerateResponse } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'
import {
  canPublishNote, draftRequestId, draftText, formLinkFor, knowledgePreviewText, noteTextIssue, personalDraftsApi,
  type DraftDestination, type DraftDetail, type DraftFormLink, type DraftMeta, type DraftScene, type DraftText, type DraftVersion
} from '@/utils/personalDrafts'
import { projectPreviewText, summaryTextIssue } from '@/views/projects/projectSummaryDraft'
import AppModal from './AppModal.vue'
import CompactPagination from './CompactPagination.vue'
import ConfirmedDateTime from './ConfirmedDateTime.vue'

const props = defineProps<{
  scene: DraftScene
  projects: Project[]
  projectId?: number
  disabled?: boolean
  bring: DraftDestination
}>()

const store = useAppStore()
const busy = ref(false)
const mode = ref<'list' | 'edit' | 'pick' | null>(null)
const rows = ref<DraftMeta[]>([])
const pager = useClientPagination(rows, 8)
const error = ref('')
const editing = ref<DraftDetail | null>(null)
const original = ref('')
const pickId = ref<number | null>(null)
const formLink = ref<DraftFormLink | null>(null)
const title = computed(() => mode.value === 'edit' ? '编辑我的草稿'
  : mode.value === 'pick' ? '选择发布项目' : '我的草稿')
const projectsById = computed(() => new Map(props.projects.map(p => [p.id, p])))
const publishable = computed(() => props.projects.filter(p => !p.deleted &&
  (props.scene === 'knowledge' ? canPublishNote(p, store) : store.canManageProjectSummary(p))))
const dirty = computed(() => !!editing.value && original.value !== JSON.stringify(editing.value))
const kind = computed(() => props.scene === 'knowledge' ? '项目经验' : '项目总结')
type Verify = () => Promise<boolean>
let selection: { text: DraftText; link?: DraftFormLink; done?: () => void; verify?: Verify } | null = null
let createRetry: { snapshot: string; request_id: string } | null = null
let generation = 0
let formRevision = 0

function close() {
  mode.value = null
  rows.value = []
  editing.value = null
  original.value = ''
  selection = null
  pickId.value = null
  error.value = ''
}

function reset() {
  ++generation
  busy.value = false
  formLink.value = null
  createRetry = null
  close()
}

watch([() => store.state.user?.id, () => store.state.user?.role, () => store.state.user?.active,
  () => props.scene, () => props.projectId], reset, { flush: 'sync' })
onBeforeUnmount(reset)

function clearFormLink() {
  ++formRevision
  formLink.value = null
}

function linkToForm(link?: DraftFormLink) {
  formLink.value = link && link.scene === props.scene && (!props.projectId || props.projectId === link.project_id)
    ? link : null
}

function explain(message: string) {
  if (mode.value) error.value = message
  else store.toast(message, 'info')
}

async function run(action: (current: () => boolean) => Promise<void>, verify?: Verify) {
  if (props.disabled || busy.value) return
  const start = generation
  const current = () => generation === start
  error.value = ''
  busy.value = true
  try {
    if (verify) {
      if (!await verify()) {
        if (current() && mode.value === 'pick') close()
        return
      }
    } else {
      await api.verifyWritingViewer(store.state.user)
    }
    if (!current()) return
    await action(current)
  } catch (err) {
    if (!current()) return
    if (err instanceof ApiError && [401, 403].includes(err.status)) close()
    if (err instanceof ApiError && err.status === 409) {
      explain(mode.value === 'edit' ? '草稿已在其他窗口更新，本次修改仍保留。请另存一份或核对最新版本。'
        : '草稿已变化，请刷新「我的草稿」核对最新版本。')
    } else if (mode.value) {
      explain(err instanceof ApiError ? err.message : '操作未完成，请检查网络后重试。')
    } else {
      store.notifyError(err, '草稿操作未完成，请重试')
    }
  } finally {
    if (current()) busy.value = false
  }
}

function mayDiscard() {
  return !dirty.value || window.confirm('离开会放弃本次未保存的草稿修改，确定继续吗？')
}

function dismiss() {
  if (!busy.value && mayDiscard()) close()
}

function projectName(id: number | null) {
  if (!id) return '未指定项目'
  return projectsById.value.get(id)?.name || '项目 #' + id
}

function canBring(id: number | null) {
  return id ? publishable.value.some(p => p.id === id) : publishable.value.length > 0
}

function open() {
  if (!mayDiscard()) return
  return run(async current => {
    close()
    mode.value = 'list'
    pager.resetPage()
    const list = await personalDraftsApi.list(props.scene, props.projectId)
    if (current()) rows.value = list
  })
}

function validate(text: DraftText) {
  if (text.title.length > 200) return '草稿标题不能超过 200 字。'
  if (text.scene === 'progress') {
    if (!text.project_id) return '请选择项目。'
    if (text.start_date && text.end_date && text.start_date > text.end_date) return '开始日期不能晚于结束日期。'
  }
  const fields = text.scene === 'knowledge' ? [text.content] : [text.progress, text.risk, text.plans]
  if (!fields.some(s => s.trim()) && !(text.scene === 'knowledge' && text.title.trim())) return '请先填写草稿内容。'
  if (fields.some(s => s.length > 50000)) return '草稿每栏最多 50,000 字，请先精简，当前内容已保留。'
  return ''
}

async function persist(text: DraftText, edit: DraftVersion | null, current: () => boolean) {
  const problem = validate(text)
  if (problem) {
    explain(problem)
    return
  }
  const snapshot = JSON.stringify(draftText(text))
  if (!edit && snapshot !== createRetry?.snapshot) createRetry = { snapshot, request_id: draftRequestId() }
  const saved = await personalDraftsApi.save(text, edit || { request_id: createRetry!.request_id })
  if (!current()) return
  if (!edit) createRetry = null
  store.toast('已保存到「我的草稿」，仅本人可见，未发布。', 'success')
  return saved
}

async function saveForm(text: DraftText) {
  if (formLink.value?.project_id !== text.project_id || formLink.value?.scene !== text.scene) clearFormLink()
  const linked = formLink.value
  const revision = formRevision
  if (linked && text.scene === 'progress') text = { ...text, title: linked.title }
  let saved = false
  await run(async current => {
    let item
    try {
      item = await persist(text, linked, current)
    } catch (err) {
      if (linked && current() && err instanceof ApiError && [404, 409].includes(err.status)) {
        clearFormLink()
        explain('原私稿已变化，表单内容已保留。请核对「我的草稿」，再次保存可另存一份。')
        return
      }
      throw err
    }
    if (!item || formRevision !== revision) return
    linkToForm(formLinkFor(item))
    saved = true
  })
  return saved
}

function saveEdit(copy = false) {
  const text = editing.value
  if (!text) return
  return run(async current => {
    const item = await persist(text, copy ? null : text, current)
    if (!item) return
    if (item.id === formLink.value?.id) clearFormLink()
    close()
  })
}

function remove(row: DraftMeta) {
  if (!window.confirm('删除我的草稿「' + (row.title || kind.value) + '」？删除后无法恢复，已发布的内容不受影响。')) return
  return run(async current => {
    await personalDraftsApi.remove(row)
    if (!current()) return
    rows.value = rows.value.filter(d => d.id !== row.id)
    if (formLink.value?.id === row.id) clearFormLink()
    store.toast('我的草稿已删除', 'success')
  })
}

function previewText(doc: WritingGenerateResponse, projectId: number | null): DraftText {
  if (props.scene === 'knowledge') return knowledgePreviewText(doc, projectId)
  return { scene: 'progress', project_id: projectId || 0, title: doc.title, start_date: doc.start_date,
    end_date: doc.end_date, ...projectPreviewText(doc) }
}

function savePreview(doc: WritingGenerateResponse, projectId: number | null, verify: Verify) {
  return run(async current => {
    const text = previewText(doc, projectId)
    if (text.scene === 'knowledge' && !text.content) return explain('当前预览没有可保存的正文，请先补充经验内容。')
    await persist(text, null, current)
  }, verify)
}

async function deliver(target: NonNullable<typeof selection>) {
  const { text, done } = target
  const issue = text.scene === 'knowledge' ? noteTextIssue(text) : summaryTextIssue(text)
  if (issue) return explain(issue)
  if (!canBring(text.project_id)) return explain('当前没有该项目的发布权限，可以继续编辑个人草稿。')
  if (!text.project_id) {
    selection = target
    pickId.value = null
    mode.value = 'pick'
    return
  }
  if (!await props.bring(draftText(text), target.link)) return
  close()
  done?.()
}

function bringPreview(doc: WritingGenerateResponse, projectId: number | null, verify: Verify, done: () => void) {
  return run(() => deliver({ text: previewText(doc, projectId), verify, done }), verify)
}

function pick() {
  const target = selection
  const project_id = pickId.value
  if (!target || !project_id) return
  return run(() => deliver({ ...target, text: { ...target.text, project_id } }), target.verify)
}

function read(row: DraftMeta, bring = false) {
  return run(async current => {
    const item = await personalDraftsApi.get(row.id)
    if (!current()) return
    if (item.scene !== props.scene || (props.projectId && item.project_id !== props.projectId)) {
      return explain('这份草稿的项目已变化，请刷新列表。')
    }
    if (bring) return deliver({ text: draftText(item), link: formLinkFor(item) })
    editing.value = item
    original.value = JSON.stringify(item)
    mode.value = 'edit'
  })
}

defineExpose({ open, busy, savePreview, bringPreview, saveForm, clearFormLink, linkToForm, formLink, canBring })
</script>

<template>
  <button type="button" class="btn btn-sm" :disabled="disabled || busy" @click="open">我的草稿</button>
  <AppModal :open="!!mode" :title="title" width="690px" :dismissible="!busy" @close="dismiss">
    <div v-if="mode" class="draft-body">
      <div class="draft-hint t-sm t-2">
        <b class="tag tag-processing">仅本人</b>
        <span v-if="mode === 'pick'">请选择有权发布的项目，带入留言板后需手动确认发布。</span>
        <span v-else-if="scene === 'knowledge'">仅保存标题和正文。带入新建后请另行核对分类、附件和关联事项。</span>
        <span v-else>仅保存项目、日期和文字。带入新建不会修改已有项目总结。</span>
      </div>
      <p v-if="error" class="t-sm t-error" role="alert">{{ error }}</p>
      <template v-if="mode === 'list'">
        <div v-if="busy && !rows.length" class="empty t-sm t-3">正在读取草稿…</div>
        <div v-else-if="!rows.length && !error" class="empty t-sm t-3">还没有{{ projectId ? '本项目的' : '' }}{{ kind }}草稿</div>
        <div v-for="row in pager.items.value" :key="row.id" class="draft-row">
          <div class="draft-label">
            <strong>{{ row.title || kind }}</strong>
            <span class="t-xs t-2">{{ projectName(row.project_id) }} · {{ formatDateTime(row.updated_at) }} 更新</span>
            <span v-if="scene === 'progress'" class="t-xs t-3">{{ row.start_date || '未选开始日' }} 至 {{ row.end_date || '未选结束日' }}</span>
          </div>
          <div class="draft-actions">
            <button type="button" class="btn btn-sm" :disabled="busy" @click="read(row)">继续编辑</button>
            <button v-if="canBring(row.project_id)" type="button" class="btn btn-sm btn-primary" :disabled="busy" @click="read(row, true)">带入新建</button>
            <button type="button" class="btn btn-sm btn-text t-error" :disabled="busy" @click="remove(row)">删除</button>
          </div>
        </div>
        <CompactPagination v-model:page="pager.page.value" :total="rows.length" :page-size="pager.pageSize.value" unit="份" compact />
      </template>
      <label v-else-if="mode === 'pick'" class="draft-field">
        所属项目
        <select v-model="pickId" class="select" :disabled="busy">
          <option :value="null" disabled>请选择项目</option>
          <option v-for="p in publishable" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
      </label>
      <template v-else-if="editing">
        <div class="t-sm t-2">{{ projectName(editing.project_id) }} · 上次保存于 {{ formatDateTime(editing.updated_at) }}</div>
        <label class="draft-field">
          草稿标题
          <input v-model="editing.title" class="input" :disabled="busy" placeholder="填写草稿标题" />
        </label>
        <label v-if="editing.scene === 'knowledge'" class="draft-field">
          正文（{{ editing.content.length }} 字）
          <textarea v-model="editing.content" class="textarea" :disabled="busy" rows="10" />
        </label>
        <template v-else>
          <div class="draft-range">
            <ConfirmedDateTime v-model="editing.start_date" type="date" class="input" aria-label="草稿开始日期" :disabled="busy" />
            <ConfirmedDateTime v-model="editing.end_date" type="date" class="input" aria-label="草稿结束日期" :disabled="busy" />
          </div>
          <label class="draft-field">进展（{{ editing.progress.length }} 字）<textarea v-model="editing.progress" class="textarea" :disabled="busy" rows="4" /></label>
          <label class="draft-field">风险与需协调（{{ editing.risk.length }} 字）<textarea v-model="editing.risk" class="textarea" :disabled="busy" rows="3" /></label>
          <label class="draft-field">后续计划（{{ editing.plans.length }} 字）<textarea v-model="editing.plans" class="textarea" :disabled="busy" rows="3" /></label>
        </template>
        <p class="t-xs t-3">草稿每栏可存 50,000 字。带入新建时{{ scene === 'knowledge' ? '标题限 80 字，正文限 10,000 字。' : '每栏限 5,000 字。' }}</p>
      </template>
    </div>
    <template #footer>
      <button type="button" class="btn" :disabled="busy" @click="dismiss">{{ mode === 'list' ? '关闭' : '取消' }}</button>
      <button v-if="mode === 'list'" type="button" class="btn" :disabled="busy" @click="open">刷新</button>
      <template v-else-if="mode === 'edit'">
        <button type="button" class="btn" :disabled="busy" @click="open">返回列表</button>
        <button type="button" class="btn" :disabled="busy" @click="saveEdit(true)">另存一份</button>
        <button type="button" class="btn btn-primary" :disabled="busy" @click="saveEdit()">保存修改</button>
      </template>
      <button v-else-if="mode === 'pick'" type="button" class="btn btn-primary" :disabled="!pickId || busy" @click="pick">带入新建</button>
    </template>
  </AppModal>
</template>

<style scoped>
.draft-body, .draft-label, .draft-field { display:flex; flex-direction:column; gap:var(--sp-2); min-width:0 }
.draft-body { gap:var(--sp-3) }
.draft-hint, .draft-row, .draft-actions, .draft-range { display:flex; align-items:center; flex-wrap:wrap; gap:var(--sp-2) }
.draft-hint { background:var(--bg-page); padding:var(--sp-3); border-radius:var(--radius-lg) }
.draft-hint span, .draft-label { flex:1 1 200px; overflow-wrap:anywhere }
.draft-row { padding-block:var(--sp-3); border-bottom:1px solid var(--border) }
.draft-row:last-child { border-bottom:none }
.draft-label { gap:var(--sp-1) }
.draft-field { font-size:var(--fs-sm) }
.draft-range > * { flex:1 1 180px; min-width:0 }
.draft-actions { margin-left:auto }
.draft-body p { margin:0; overflow-wrap:anywhere }
</style>
