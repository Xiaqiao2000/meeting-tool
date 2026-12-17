<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { api, ApiError } from '@/api/client'
import type { PeopleImportResult } from '@/api/types'
import CompactPagination from '@/components/CompactPagination.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { roleLabel } from '@/utils/format'

const emit = defineEmits<{ imported: [] }>()
const store = useAppStore()
const picker = ref<HTMLInputElement | null>(null)
const file = shallowRef<File | null>(null)
const result = shallowRef<PeopleImportResult | null>(null)
const loading = ref(false)
const committing = ref(false)
const error = ref('')
const notice = ref('')
const errorsOnly = ref(false)
let previewRequest: AbortController | null = null
let active = true

const filteredRows = computed(() => {
  const rows = result.value?.rows ?? []
  return errorsOnly.value ? rows.filter(row => row.error) : rows
})
const previewPagination = useClientPagination(filteredRows, 25)
const visibleRows = previewPagination.items

watch(errorsOnly, () => {
  previewPagination.resetPage()
})
const canCommit = computed(() => Boolean(
  file.value && result.value?.preview_key && result.value.rows.length &&
  result.value.errors === 0 && !loading.value && !committing.value && !error.value
))

function clearFile() {
  if (committing.value) return
  previewRequest?.abort()
  previewRequest = null
  file.value = null
  result.value = null
  loading.value = false
  error.value = ''
  notice.value = ''
  previewPagination.resetPage()
}

function showResult(data: PeopleImportResult) {
  result.value = data
  errorsOnly.value = data.errors > 0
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
    const data = await api.importPeopleExcel(selected, { mode: 'preview', signal: request.signal })
    if (request.signal.aborted) return
    showResult(data)
    if (data.rows.length && !data.errors && !data.preview_key) error.value = '未取得有效预览，请重新预览文件。'
  } catch (err) {
    if (!request.signal.aborted) error.value = err instanceof Error ? err.message : '文件预览失败'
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
  preview(selected)
}

function isRowResult(value: unknown): value is PeopleImportResult {
  if (!value || typeof value !== 'object') return false
  return 'rows' in value && Array.isArray(value.rows) &&
    'created' in value && typeof value.created === 'number' &&
    'updated' in value && typeof value.updated === 'number' &&
    'errors' in value && typeof value.errors === 'number'
}

async function commit() {
  const selected = file.value
  const previewKey = result.value?.preview_key
  if (!selected || !previewKey || !canCommit.value) return
  committing.value = true
  error.value = ''
  notice.value = ''
  try {
    const data = await api.importPeopleExcel(selected, { mode: 'commit', previewKey })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    store.toast(`导入完成，新增 ${data.created} 人，更新 ${data.updated} 人。`, 'success')
    emit('imported')
  } catch (err) {
    if (!active) return
    if (err instanceof ApiError && err.status === 409) {
      preview(selected, '人员信息已变化。请核对重新生成的预览，再次确认导入。')
    } else {
      if (err instanceof ApiError && err.status === 422 && isRowResult(err.data)) showResult(err.data)
      else result.value = null
      error.value = err instanceof Error ? err.message : '人员导入失败，请重新预览。'
    }
  } finally {
    committing.value = false
  }
}

const KNOWN_ROLES = new Set(['admin', 'sre', 'member', 'pending'])

function formatRowRole(role: string): string {
  if (!role) return '—'
  return KNOWN_ROLES.has(role) ? roleLabel(role) : role
}

onBeforeUnmount(() => {
  active = false
  previewRequest?.abort()
})
defineExpose({ canCommit, committing, commit })
</script>

<template>
  <section class="excel-import" aria-label="Excel 人员导入">
    <div class="excel-help">
      <a class="btn btn-file-template" :href="api.peopleTemplateUrl()" download="人员导入模板.xlsx">下载人员模板</a>
      <p>
        在「人员导入」工作表填写域账号与姓名（域账号须以字母或数字开头，支持字母、数字、<code>.</code>、<code>_</code>、<code>-</code> 及中间空格，最长 128 位）。
      </p>
      <p v-if="store.isDedicatedAdmin.value">
        <strong>角色与覆盖规则：</strong>新增及待开通账号「角色」必填（系统 SRE / 普通成员）；更新已有账号时，角色、部门、邮箱、手机号留空保留原值；内置 <code>admin</code> 禁止修改。
      </p>
      <p v-else-if="store.isSre.value">
        <strong>角色与覆盖规则：</strong>系统 SRE 仅可导入或开通「普通成员」，不可授予系统 SRE 或修改现有系统 SRE / 内置 <code>admin</code>；更新已有账号时，部门、邮箱和手机号留空保留原值。
      </p>
      <p v-else class="t-xs t-3">
        更新已有账号时，部门、邮箱和手机号留空保留原值；内置 <code>admin</code> 禁止修改。
      </p>
    </div>

    <div class="excel-file">
      <input ref="picker" type="file" accept=".xlsx" aria-label="Excel 人员文件" hidden @change="selectFile" />
      <button type="button" class="btn" :disabled="committing" @click="picker?.click()">
        {{ file ? '更换人员文件' : '选择人员文件' }}
      </button>
      <span v-if="file" class="file-name">{{ file.name }}</span>
      <span v-else class="t-2">选择 .xlsx 文件自动预览（最多 1000 人、2 MiB）。</span>
      <button v-if="file" type="button" class="btn btn-text" :disabled="committing" @click="clearFile">移除文件</button>
    </div>

    <p v-if="notice" class="excel-message" role="status">{{ notice }}</p>
    <p v-if="loading" class="t-2" role="status">正在预览人员数据…</p>
    <div v-if="error" class="excel-message t-error" role="alert">
      <span>{{ error }}</span>
      <button v-if="file" type="button" class="btn btn-sm" :disabled="committing || loading" @click="preview(file)">
        重新预览
      </button>
    </div>

    <template v-if="result">
      <div class="preview-head">
        <h3 class="t-h3">导入预览</h3>
        <p role="status">新增 {{ result.created }} 人 · 更新 {{ result.updated }} 人 · 错误 {{ result.errors }} 行</p>
        <label v-if="result.errors" class="errors-only">
          <input v-model="errorsOnly" type="checkbox" /> 只看错误行
        </label>
      </div>
      <div v-if="result.rows.length" class="table-wrap excel-table">
        <table class="table" aria-label="人员导入工作表预览">
          <thead>
            <tr>
              <th>工作表行号</th><th>账号</th><th>姓名</th><th>角色</th><th>部门</th><th>邮箱</th><th>手机号</th><th>处理结果</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in visibleRows" :key="row.row" :class="{ 'row-has-error': Boolean(row.error) }">
              <td class="t-num">{{ row.row }}</td>
              <td class="t-num">{{ row.id || '—' }}</td>
              <td>{{ row.name || '—' }}</td>
              <td>
                <span v-if="row.role === 'pending'" class="tag tag-warning">{{ roleLabel('pending') }}</span>
                <span v-else>{{ formatRowRole(row.role) }}</span>
              </td>
              <td>{{ row.dept || '—' }}</td>
              <td>{{ row.email || '—' }}</td>
              <td>{{ row.mobile || '—' }}</td>
              <td :class="{ 't-error': Boolean(row.error) }">
                <template v-if="row.error">{{ row.error }}</template>
                <span v-else class="tag" :class="row.action === 'create' ? 'tag-processing' : 'tag-success'">
                  {{ row.action === 'create' ? '新增' : '更新' }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="t-2">「人员导入」工作表没有可导入的数据行。</p>
      <CompactPagination
        v-if="filteredRows.length > 0"
        v-model:page="previewPagination.page.value"
        v-model:page-size="previewPagination.pageSize.value"
        :total="previewPagination.total.value"
        :page-sizes="[25, 50, 100]"
        unit="行"
        compact
      />
    </template>
  </section>
</template>

<style scoped>
.excel-import { display: grid; gap: var(--sp-4); }
.excel-import p, .excel-import h3 { margin: 0; }
.excel-help { display: grid; justify-items: start; gap: 6px; color: var(--text-2); font-size: var(--fs-sm); line-height: 1.6; }
.excel-help a { margin-bottom: 4px; }
.excel-help code {
  font-family: var(--font-num);
  font-size: var(--fs-xs);
  background: var(--bg-page);
  border: 1px solid var(--border);
  padding: 0 0.35em;
  border-radius: var(--radius-sm);
}
.excel-file, .preview-head, .excel-message {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px 14px;
}
.file-name { overflow-wrap: anywhere; font-weight: 500; }
.preview-head { border-top: 1px solid var(--border); padding-top: var(--sp-3); }
.errors-only { display: inline-flex; align-items: center; gap: var(--sp-1); margin-left: auto; font-size: var(--fs-sm); white-space: nowrap; }
.excel-table { max-height: clamp(240px, 38dvh, 520px); overflow: auto; }
.excel-table th { position: sticky; top: 0; z-index: 1; background: var(--table-head-bg, var(--bg-page)); white-space: nowrap; }
.excel-table td { min-width: 4em; white-space: normal; overflow-wrap: anywhere; }
.excel-table td:last-child { min-width: clamp(140px, 12em, 240px); }
.row-has-error td { background: var(--error-bg); }
</style>
