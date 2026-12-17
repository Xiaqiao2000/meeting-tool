<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type { TodoImportPreviewRow, TodoImportResult, TodoImportScope } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { priorityLabel, priorityTagClass, shortDate } from '@/utils/format'

const props = defineProps<{
  open: boolean
  scope?: TodoImportScope
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'imported', created: number): void
}>()

const store = useAppStore()
const picker = ref<HTMLInputElement | null>(null)
const file = shallowRef<File | null>(null)
const result = shallowRef<TodoImportResult | null>(null)
const loading = ref(false)
const committing = ref(false)
const error = ref('')
const notice = ref('')
const errorsOnly = ref(false)
let previewRequest: AbortController | null = null
let active = true

const allRows = computed<TodoImportPreviewRow[]>(() => result.value?.rows ?? [])
const totalRowCount = computed(() => allRows.value.length)
const errorRowCount = computed(
  () => allRows.value.filter((row) => Array.isArray(row.errors) && row.errors.length > 0).length
)
const validRowCount = computed(() => totalRowCount.value - errorRowCount.value)

const filteredRows = computed(() => {
  if (!errorsOnly.value) return allRows.value
  return allRows.value.filter((row) => Array.isArray(row.errors) && row.errors.length > 0)
})

const previewPagination = useClientPagination(filteredRows, 20)
const visibleRows = previewPagination.items

watch(errorsOnly, () => {
  previewPagination.resetPage()
})

const canCommit = computed(() =>
  Boolean(
    file.value &&
      result.value?.valid &&
      result.value?.preview_key &&
      totalRowCount.value > 0 &&
      errorRowCount.value === 0 &&
      !loading.value &&
      !committing.value &&
      !error.value
  )
)

function clearFile() {
  if (committing.value) return
  previewRequest?.abort()
  previewRequest = null
  file.value = null
  result.value = null
  loading.value = false
  error.value = ''
  notice.value = ''
  errorsOnly.value = false
  previewPagination.resetPage()
}

function showResult(data: TodoImportResult) {
  result.value = data
  const hasErr = (data.rows || []).some((row) => Array.isArray(row.errors) && row.errors.length > 0)
  errorsOnly.value = hasErr
  previewPagination.resetPage()
}

async function preview(selected: File, message = '') {
  previewRequest?.abort()
  const request = new AbortController()
  previewRequest = request
  file.value = selected
  result.value = null
  error.value = ''
  notice.value = message
  loading.value = true
  try {
    const data = await api.previewTodosExcel(selected, request.signal, props.scope)
    if (request.signal.aborted) return
    showResult(data)
    if (data.rows.length > 0 && data.valid && !data.preview_key) {
      error.value = '未取得有效预览凭证，请重新预览文件。'
    }
  } catch (err) {
    if (!request.signal.aborted) {
      error.value = err instanceof Error ? err.message : '文件预览失败'
    }
  } finally {
    if (previewRequest === request) {
      previewRequest = null
      loading.value = false
    }
  }
}

function selectFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const selected = input.files?.[0]
  input.value = ''
  if (!selected || committing.value) return
  clearFile()
  if (!/\.xlsx$/i.test(selected.name)) {
    error.value = '请选择 .xlsx 格式的 Excel 文件。'
    return
  }
  if (selected.size > 2 * 1024 * 1024) {
    error.value = '文件超过 2 MiB，请缩小文件或分批导入。'
    return
  }
  void preview(selected)
}

function isTodoImportResult(value: unknown): value is TodoImportResult {
  if (!value || typeof value !== 'object') return false
  return (
    'rows' in value &&
    Array.isArray((value as TodoImportResult).rows) &&
    'valid' in value &&
    typeof (value as TodoImportResult).valid === 'boolean'
  )
}

async function commit() {
  const selected = file.value
  const previewKey = result.value?.preview_key
  if (!selected || !previewKey || !canCommit.value) return
  committing.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await api.commitTodosExcel(selected, previewKey, props.scope)
    if (!active) return
    const created = typeof res.created === 'number' ? res.created : validRowCount.value
    store.toast(`已导入 ${created} 条待办`, 'success')
    store.emitLiveSync('todo')
    emit('imported', created)
    emit('close')
  } catch (err) {
    if (!active) return
    if (err instanceof ApiError && err.status === 409) {
      void preview(selected, '数据或预览凭证已变化，已自动重新预览，请核对后再次确认导入。')
    } else {
      if (err instanceof ApiError && err.status === 422 && isTodoImportResult(err.data)) {
        showResult(err.data)
      } else {
        result.value = null
      }
      error.value = err instanceof Error ? err.message : '导入待办失败，请重新预览。'
    }
  } finally {
    committing.value = false
  }
}

function handleClose() {
  if (committing.value) return
  emit('close')
}

function isKnownPriority(pri?: string): pri is 'urgent' | 'high' | 'medium' | 'low' {
  return pri === 'urgent' || pri === 'high' || pri === 'medium' || pri === 'low'
}

function formatRowPriority(pri?: string): string {
  if (!pri) return '—'
  return isKnownPriority(pri) ? priorityLabel(pri) : pri
}

function formatRowAssignee(assignee?: string): string {
  if (!assignee) return '—'
  const person = store.personOf(assignee)
  if (!person) return assignee
  return person.name && person.name !== assignee ? `${person.name}（${assignee}）` : assignee
}

function formatRowDates(row: TodoImportPreviewRow): string {
  const s = row.start_date ? shortDate(row.start_date) : ''
  const e = row.end_date ? shortDate(row.end_date) : ''
  if (s && e) return `${s} ~ ${e}`
  if (s) return `${s} 起`
  if (e) return `截止 ${e}`
  return '—'
}

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) {
      clearFile()
    }
  }
)

onBeforeUnmount(() => {
  active = false
  previewRequest?.abort()
})
</script>

<template>
  <AppModal
    :open="open"
    title="批量导入待办"
    width="1120px"
    :dismissible="!committing"
    @close="handleClose"
  >
    <section class="excel-import" aria-label="Excel 待办导入">
      <div class="excel-help">
        <a
          class="btn btn-file-template"
          :href="api.todosTemplateUrl(scope)"
          download="待办导入模板.xlsx"
        >
          下载待办模板
        </a>
        <p>
          「待办导入」表必填 <code>里程碑ID</code>、<code>待办标题</code>、<code>跟进人账号</code>。可用项目和 ID 见「里程碑参考」表。
        </p>
        <p class="t-xs t-3">
          选填优先级（紧急 / 高 / 中 / 低，默认中）、开始日期、截止日期（YYYY-MM-DD）、说明、阻塞原因。
        </p>
        <p class="t-xs t-3">仅支持新增，每次最多 1000 条，文件不超过 2 MiB。</p>
      </div>

      <div class="excel-file">
        <input
          ref="picker"
          type="file"
          accept=".xlsx"
          aria-label="待办导入 Excel 文件"
          hidden
          @change="selectFile"
        />
        <button type="button" class="btn" :disabled="committing" @click="picker?.click()">
          {{ file ? '更换待办文件' : '选择待办文件' }}
        </button>
        <span v-if="file" class="file-name">{{ file.name }}</span>
        <span v-else class="t-2">选择 .xlsx 文件后自动校验并预览。</span>
        <button
          v-if="file"
          type="button"
          class="btn btn-text"
          :disabled="committing"
          @click="clearFile"
        >
          移除文件
        </button>
      </div>

      <p v-if="notice" class="excel-message t-2" role="status">{{ notice }}</p>
      <p v-if="loading" class="t-2" role="status">正在校验并预览待办数据…</p>
      <div v-if="error" class="excel-message t-error" role="alert">
        <span>{{ error }}</span>
        <button
          v-if="file"
          type="button"
          class="btn btn-sm"
          :disabled="committing || loading"
          @click="preview(file)"
        >
          重新预览
        </button>
      </div>

      <template v-if="result">
        <div class="preview-head">
          <h3 class="t-h3">导入预览</h3>
          <div class="preview-summary" role="status">
            <span>总行数 <b class="t-num">{{ totalRowCount }}</b></span>
            <span class="summary-sep">·</span>
            <span class="summary-valid">可导入 <b class="t-num">{{ validRowCount }}</b></span>
            <span class="summary-sep">·</span>
            <span :class="errorRowCount > 0 ? 'summary-error' : 't-3'">
              错误 <b class="t-num">{{ errorRowCount }}</b>
            </span>
          </div>
          <label v-if="errorRowCount > 0" class="errors-only">
            <input v-model="errorsOnly" type="checkbox" />
            只看错误行（{{ errorRowCount }}）
          </label>
        </div>

        <div v-if="allRows.length > 0" class="table-wrap excel-table">
          <table class="table" aria-label="待办导入预览表">
            <thead>
              <tr>
                <th class="col-row">行号</th>
                <th class="col-project">项目</th>
                <th class="col-milestone">里程碑</th>
                <th class="col-title">待办标题</th>
                <th class="col-assignee">跟进人</th>
                <th class="col-priority">优先级</th>
                <th class="col-date">计划日期</th>
                <th class="col-result">校验状态 / 错误原因</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in visibleRows"
                :key="row.row"
                :class="{ 'row-has-error': row.errors && row.errors.length > 0 }"
              >
                <td class="t-num">{{ row.row }}</td>
                <td>{{ row.project_name || '—' }}</td>
                <td>{{ row.milestone_title || '—' }}</td>
                <td class="t-1">{{ row.title || '—' }}</td>
                <td>{{ formatRowAssignee(row.assignee) }}</td>
                <td>
                  <span
                    v-if="isKnownPriority(row.priority)"
                    class="tag"
                    :class="priorityTagClass(row.priority)"
                  >
                    {{ formatRowPriority(row.priority) }}
                  </span>
                  <span v-else>{{ formatRowPriority(row.priority) }}</span>
                </td>
                <td class="t-num t-xs col-date-cell">{{ formatRowDates(row) }}</td>
                <td>
                  <template v-if="row.errors && row.errors.length > 0">
                    <div class="row-errors">{{ row.errors.join('；') }}</div>
                  </template>
                  <span v-else class="tag tag-success">可导入</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="t-2">工作表中没有可导入的数据行。</p>

        <CompactPagination
          v-if="filteredRows.length > 0"
          v-model:page="previewPagination.page.value"
          v-model:page-size="previewPagination.pageSize.value"
          :total="previewPagination.total.value"
          :page-sizes="[20, 50, 100]"
          :hide-single-page="false"
          unit="行"
          compact
        />
      </template>
    </section>

    <template #footer>
      <span
        v-if="result && !result.valid"
        class="import-footer-hint t-xs summary-error"
        role="status"
      >
        存在 {{ errorRowCount }} 行校验错误，请修正后重新上传预览
      </span>
      <button type="button" class="btn" :disabled="committing" @click="handleClose">取消</button>
      <button
        type="button"
        class="btn btn-file-import"
        :disabled="!canCommit"
        @click="commit"
      >
        {{ committing ? '导入中…' : `确认导入待办${validRowCount > 0 && canCommit ? `（${validRowCount} 条）` : ''}` }}
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.excel-import {
  display: grid;
  gap: var(--sp-4);
}
.excel-import p,
.excel-import h3 {
  margin: 0;
}
.excel-help {
  display: grid;
  justify-items: start;
  gap: var(--sp-2);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: var(--lh-normal);
}
.excel-help a {
  margin-bottom: var(--sp-1);
}
.excel-help code {
  font-family: var(--font-num);
  font-size: var(--fs-xs);
  background: var(--bg-page);
  border: 1px solid var(--border);
  padding: 0 0.35em;
  border-radius: var(--radius-sm);
}
.excel-file,
.preview-head,
.excel-message {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-4);
}
.file-name {
  overflow-wrap: anywhere;
  font-weight: 500;
}
.preview-head {
  border-top: 1px solid var(--border);
  padding-top: var(--sp-3);
}
.preview-summary {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-2);
}
.summary-valid {
  color: var(--success-text);
}
.summary-error {
  color: var(--error-text);
}
.summary-sep {
  color: var(--text-4);
}
.errors-only {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  margin-left: auto;
  font-size: var(--fs-sm);
  white-space: nowrap;
  cursor: pointer;
}
.excel-table {
  max-height: clamp(240px, 38dvh, 480px);
  overflow: auto;
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
}
.excel-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--table-head-bg, var(--bg-page));
  white-space: nowrap;
}
.excel-table .col-row {
  width: clamp(56px, 4.5em, 80px);
}
.excel-table .col-project {
  min-width: clamp(110px, 9em, 180px);
}
.excel-table .col-milestone {
  min-width: clamp(110px, 9em, 180px);
}
.excel-table .col-title {
  min-width: clamp(140px, 12em, 240px);
}
.excel-table .col-assignee {
  min-width: clamp(96px, 8em, 156px);
}
.excel-table .col-priority {
  width: clamp(68px, 5.2em, 96px);
}
.excel-table .col-date {
  min-width: clamp(128px, 10em, 190px);
}
.excel-table .col-date-cell {
  white-space: nowrap;
}
.excel-table .col-result {
  min-width: clamp(160px, 13em, 260px);
}
.excel-table td {
  white-space: normal;
  overflow-wrap: anywhere;
}
.row-has-error td {
  background: var(--error-bg);
}
.row-errors {
  color: var(--error-text);
  font-size: var(--fs-xs);
  line-height: var(--lh-tight);
}
.import-footer-hint {
  margin-right: auto;
  align-self: center;
}
</style>
