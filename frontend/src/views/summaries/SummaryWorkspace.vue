<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  QuarterlyProjectOption,
  SummaryHistoryItem,
  WritingPeriod,
  WritingReportListItem,
  WritingScope
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'
import { PERIOD_OPTIONS, periodLabel, quarterKey, quarterRange, sceneLabel, scopeLabel } from './summary'
import type { SummaryHistory } from './summary'

const props = defineProps<{
  scope: WritingScope
  period: WritingPeriod
  projects: QuarterlyProjectOption[]
  projectId: number | null
  loadingProjects: boolean
  busy: boolean
  history: SummaryHistory
  current: string
  quarterly?: boolean
  editing?: boolean
}>()
const emit = defineEmits<{
  scope: [scope: WritingScope]
  project: [event: Event]
  period: [period: WritingPeriod]
  open: [item: SummaryHistoryItem]
  delete: [item: WritingReportListItem]
  refresh: []
}>()
const store = useAppStore()
const scopes = computed(() => {
  const opts: { value: WritingScope; label: string }[] = [
    { value: 'personal', label: '个人总结' }, { value: 'project', label: '项目总结' }
  ]
  if (store.isManager.value) opts.push({ value: 'team', label: '团队汇总' })
  return opts
})
const shared = computed(() => props.quarterly && props.scope === 'project')
const showHistory = ref(!props.quarterly && window.innerWidth >= 1120)
const search = ref('')
const filter = ref('all')
const page = ref(1)
const pageSize = 8

const cards = computed(() => {
  const rows = props.history.items.filter(item => store.isManager.value || item.scope !== 'team')
  return rows.map(item => {
    const quarter = 'source' in item
    const special = !quarter && item.scene !== 'summary'
    const dates = quarter
      ? quarterRange(item.year, item.quarter)
      : { start: item.start_date, end: item.end_date }
    const title = quarter ? `${item.year} Q${item.quarter} · ${item.title}` : item.title
    const period = quarter ? 'quarter' : item.period
    const kind = special ? sceneLabel(item.scene) : periodLabel(period)
    const visibility = quarter && item.scope === 'project' ? '项目共享' : '仅本人'
    const note = quarter
      ? (item.edition ? `已定稿至 V${item.edition}` : '季度草稿')
      : formatDateTime(item.updated_at).slice(0, 16)
    const preview = !quarter ? (item.preview || '').trim() : ''
    const canDelete = !quarter && item.status === 'draft'
    return {
      item, key: quarter ? quarterKey(item) : 'report:' + item.id,
      title, dates, kind, period, special, visibility, note, preview, canDelete,
      keywords: [title, preview, dates.start, dates.end, kind, visibility, scopeLabel(item.scope), period === 'quarter' ? '季度总结' : ''].join(' ').toLowerCase()
    }
  }).sort((a, b) => b.dates.end.localeCompare(a.dates.end))
})
const groups = computed(() => {
  const opts = [{ key: 'all', label: '全部' }, { key: 'personal', label: '个人' }, { key: 'project', label: '项目' }]
  if (store.isManager.value) opts.push({ key: 'team', label: '团队' })
  opts.push({ key: 'quarter', label: '季报' }, { key: 'auto', label: '自动草稿' })
  return opts.map(g => ({ ...g, count: cards.value.filter(row => matches(row, g.key)).length }))
})
function matches(row: typeof cards.value[number], key: string) {
  if (key === 'quarter') return row.period === 'quarter'
  if (key === 'auto') return row.special
  return key === 'all' || row.item.scope === key
}
const filtered = computed(() => {
  const query = search.value.toLowerCase().trim()
  return cards.value.filter(row => matches(row, filter.value) && row.keywords.includes(query))
})
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))
watch([search, filter], () => { page.value = 1 })
watch(pages, n => { page.value = Math.min(page.value, n) })
watch([() => store.state.user?.id, () => store.state.user?.role], () => {
  search.value = ''
  filter.value = 'all'
  page.value = 1
})

function toggleHistory() {
  showHistory.value = !showHistory.value
  if (showHistory.value) emit('refresh')
}
</script>

<template>
  <div class="wsc-page" lang="zh-CN">
    <section class="card wsc-top-card" aria-label="工作总结生成参数">
      <div class="wsc-top-head">
        <div class="wsc-title-group">
          <h1 class="t-h2">工作总结</h1>
          <span class="tag" :class="shared ? 'tag-processing' : 'tag-default'">
            {{ shared ? '项目共享' : '仅本人可见' }}
          </span>
          <span class="t-xs t-2 visibility-note">
            {{ shared ? '汇报人、跟进人和专用管理员可查看项目季报' : '个人草稿与定稿不会自动共享' }}
          </span>
        </div>
        <div class="wsc-head-actions">
          <slot name="extra" />
          <button class="btn btn-sm" type="button" :aria-expanded="showHistory" @click="toggleHistory">
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 11a9 9 0 1 1 2.6 7.3M3 5v6h6M12 7v5l3 2"/>
            </svg>
            {{ showHistory ? '收起历史' : '历史总结与草稿' }}
          </button>
        </div>
      </div>
      <div class="summary-options">
        <div class="form-unit">
          <span class="field-label">总结范围</span>
          <div class="tabs-pill" role="group" aria-label="总结范围">
            <button
              v-for="item in scopes" :key="item.value" type="button" class="tab"
              :class="{ active: scope === item.value }" :aria-pressed="scope === item.value"
              :disabled="busy" @click="emit('scope', item.value)"
            >{{ item.label }}</button>
          </div>
          <select
            v-if="scope === 'project'" class="select wsc-project-select" aria-label="选择项目"
            :value="projectId ?? ''" :disabled="loadingProjects || !projects.length || busy"
            @change="emit('project', $event)"
          >
            <option v-if="!projects.length || !projectId" value="" disabled>
              {{ loadingProjects ? '加载项目中…' : projects.length ? '请选择项目' : '暂无可访问项目' }}
            </option>
            <option v-for="proj in projects" :key="proj.id" :value="proj.id">
              {{ proj.name }}{{ quarterly && !proj.can_write ? '（只读）' : '' }}
            </option>
          </select>
        </div>
        <div class="form-unit">
          <span class="field-label">统计周期</span>
          <div class="tabs-pill period-tabs" role="group" aria-label="统计周期">
            <button
              v-for="item in PERIOD_OPTIONS" :key="item.value" type="button" class="tab"
              :class="{ active: period === item.value }" :aria-pressed="period === item.value"
              :disabled="busy" @click="emit('period', item.value)"
            >{{ item.label }}</button>
          </div>
        </div>
      </div>
      <div class="summary-controls">
        <div class="form-unit date-unit">
          <span class="field-label">统计日期</span>
          <slot name="dates" />
        </div>
        <div v-if="!editing" class="wsc-ctl-generate">
          <slot name="actions" />
        </div>
      </div>
      <div v-if="$slots.range" class="wsc-range-bar">
        <slot name="range" />
      </div>
    </section>
    <slot name="notice" />

    <div class="wsc-main-grid" :class="{ 'history-open': showHistory }">
      <aside v-if="showHistory" class="card wsc-sidebar" aria-label="历史工作总结列表">
        <div class="wsc-side-hd">
          <div class="flex items-center justify-between">
            <h2 class="t-h3">历史总结与草稿</h2>
            <button type="button" class="btn btn-sm btn-text" :disabled="history.loading" @click="emit('refresh')">
              {{ history.loading ? '刷新中…' : '刷新' }}
            </button>
          </div>
          <div class="wsc-filter-chips" role="group" aria-label="报告分类筛选">
            <button
              v-for="g in groups" :key="g.key" type="button" class="wsc-filter-pill"
              :class="{ active: filter === g.key }" :aria-pressed="filter === g.key" @click="filter = g.key"
            >{{ g.label }} <span class="t-num">{{ g.count }}</span></button>
          </div>
          <input v-model="search" type="search" class="input wsc-search-input" placeholder="搜索标题、项目或日期" aria-label="搜索历史报告" />
        </div>
        <div v-if="history.error" class="wsc-side-empty is-err">
          <p class="t-xs">{{ history.error }}</p>
          <button type="button" class="btn btn-sm mt-2" @click="emit('refresh')">重试加载</button>
        </div>
        <div v-else-if="history.loading && !cards.length" class="wsc-side-skeleton">
          <div v-for="n in 4" :key="n" class="skeleton wsc-sk-item" />
        </div>
        <div v-else-if="!visible.length" class="wsc-side-empty t-xs t-3">
          {{ cards.length ? '没有符合条件的总结' : '保存后的总结和季度草稿会出现在这里。' }}
        </div>
        <template v-else>
          <ul class="wsc-report-list">
            <li v-for="card in visible" :key="card.key" class="wsc-report-row">
              <button
                type="button" class="wsc-report-item" :class="{ active: current === card.key }"
                :aria-current="current === card.key ? 'true' : undefined" :disabled="busy"
                @click="emit('open', card.item)"
              >
                <span class="wsc-report-top">
                  <span class="tag" :class="card.item.status === 'final' ? 'tag-success' : 'tag-default'">
                    {{ card.item.status === 'final' ? '已定稿' : '草稿' }}
                  </span>
                  <span class="tag tag-processing">{{ scopeLabel(card.item.scope) }}</span>
                  <span class="t-xs t-2">{{ card.special ? '自动草稿 · ' : '' }}{{ card.kind }}</span>
                </span>
                <span class="wsc-report-title">{{ card.title || '未命名工作总结' }}</span>
                <span v-if="card.preview" class="wsc-report-preview t-xs t-2">{{ card.preview }}</span>
                <span class="t-xs t-2 t-num">
                  {{ card.dates.start === card.dates.end ? card.dates.start : card.dates.start + ' 至 ' + card.dates.end }}
                </span>
                <span class="wsc-report-meta t-xs t-3 t-num">
                  <span :class="{ 'shared-label': card.visibility === '项目共享' }">{{ card.visibility }}</span>
                  <span>{{ card.note }}</span>
                </span>
              </button>
              <button
                v-if="card.canDelete"
                type="button"
                class="wsc-report-del"
                title="删除草稿"
                aria-label="删除草稿"
                :disabled="busy"
                @click.stop="emit('delete', card.item as WritingReportListItem)"
              >删除</button>
            </li>
          </ul>
          <div v-if="pages > 1" class="history-pages t-xs t-2">
            <button class="btn btn-sm" type="button" :disabled="page <= 1" @click="page--">上一页</button>
            <span>{{ page }} / {{ pages }}</span>
            <button class="btn btn-sm" type="button" :disabled="page >= pages" @click="page++">下一页</button>
          </div>
        </template>
      </aside>
      <slot />
    </div>
  </div>
</template>

<style scoped>
.wsc-page {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  min-width: 0;
  container-type: inline-size;
}
.wsc-top-card, .wsc-sidebar { min-width: 0; margin: 0; border: 1px solid var(--border); }
.wsc-top-head, .wsc-title-group, .wsc-head-actions, .summary-options, .summary-controls,
.form-unit, .wsc-ctl-generate, .wsc-range-bar, .history-pages {
  display: flex;
  min-width: 0;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.wsc-top-head, .wsc-range-bar, .history-pages { justify-content: space-between; }
.wsc-top-head { padding-bottom: var(--sp-3); border-bottom: 1px solid var(--border-2); }
.wsc-title-group h1 { margin-right: var(--sp-1); }
.wsc-head-actions { margin-left: auto; }
.summary-options, .summary-controls {
  padding-top: var(--sp-3);
  gap: var(--sp-3) var(--sp-6);
}
.field-label { flex: none; font-size: var(--fs-sm); font-weight: 500; color: var(--text-2); }
.form-unit .tabs-pill { min-width: 0; max-width: 100%; flex-wrap: wrap; }
.form-unit .tab {
  justify-content: center;
  white-space: nowrap;
  border: 1px solid transparent;
  background: transparent;
  padding: 4px clamp(8px, 1cqi, 14px);
}
.form-unit .tab:hover:not(:disabled) { color: var(--primary-active); }
.form-unit .tab.active {
  background: var(--bg-card);
  border-color: var(--primary-border);
  color: var(--primary-active);
  font-weight: 600;
}
.form-unit .wsc-project-select { width: clamp(150px, 18cqi, 280px); max-width: 100%; }
.wsc-ctl-generate { margin-left: auto; }
.wsc-range-bar {
  margin-top: var(--sp-3);
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--border-2);
}
.date-unit :deep(.wsc-date-sub) {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  align-items: center;
  min-width: 0;
  max-width: 100%;
}
.date-unit :deep(.wsc-date-sub .btn) { height: var(--ctl-md); min-width: 3.9em; }
.date-unit :deep(.wsc-date-sub .date-trigger) {
  width: 11em;
  max-width: 100%;
  flex: none;
  min-width: 0;
}
.date-unit :deep(.wsc-date-sub .select), .wsc-ctl-generate :deep(.wsc-style-select) {
  width: auto;
  min-width: 0;
  max-width: 100%;
}
.wsc-main-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: var(--sp-3);
}
.wsc-main-grid.history-open { grid-template-columns: clamp(265px, 24cqi, 338px) minmax(0, 1fr); }
.history-pages { margin-top: var(--sp-3); }
.shared-label { color: var(--primary-active); }
.wsc-side-hd {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--border-2);
}

.wsc-filter-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
}

.wsc-filter-pill {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  padding: 2px var(--sp-2);
  min-height: var(--ctl-xs);
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: 0.14s ease;
}

.wsc-filter-pill:hover {
  border-color: var(--primary);
  color: var(--primary);
}

.wsc-filter-pill.active {
  background: var(--primary-bg);
  border-color: var(--primary);
  color: var(--primary);
  font-weight: 600;
}

.wsc-search-input {
  min-height: var(--ctl-sm);
  height: var(--ctl-sm);
  font-size: var(--fs-xs);
}

.wsc-side-skeleton {
  padding-top: var(--sp-3);
}

.wsc-sk-item {
  height: var(--ctl-lg);
}

.wsc-side-empty {
  padding: var(--sp-6) var(--sp-2);
  text-align: center;
}

.wsc-side-empty.is-err {
  color: var(--error-text);
}

.wsc-report-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
  max-height: clamp(480px, 68vh, 840px);
  overflow-y: auto;
  padding-right: 2px;
}

.wsc-report-item {
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-page);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  transition:
    border-color 0.14s ease,
    background-color 0.14s ease,
    box-shadow 0.14s ease;
}

.wsc-report-item:hover {
  border-color: var(--primary-border);
  background: var(--bg-card);
}

.wsc-report-item.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  box-shadow: var(--shadow-1);
}

.wsc-report-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1);
}

.wsc-report-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.wsc-report-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.wsc-report-row {
  position: relative;
}

.wsc-report-preview {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.45;
  color: var(--text-2);
}

.wsc-report-del {
  position: absolute;
  top: var(--sp-2);
  right: var(--sp-2);
  padding: 2px 6px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}

.wsc-report-row:hover .wsc-report-del,
.wsc-report-row:focus-within .wsc-report-del {
  opacity: 1;
}

.wsc-report-del:hover:not(:disabled) {
  color: var(--error-text);
  background: var(--error-bg, var(--bg-hover));
}

.wsc-report-meta { width: 100%; color: var(--text-2); }
.wsc-report-item:disabled { cursor: default; }
@container (max-width: 960px) {
  .wsc-main-grid.history-open { grid-template-columns: minmax(0, 1fr); }
  .wsc-report-list { max-height: 272px; }
  .wsc-ctl-generate { margin-left: 0; }
  .visibility-note { display: none; }
}
@container (max-width: 640px) {
  .summary-options, .summary-controls { gap: var(--sp-3); }
  .form-unit { width: 100%; }
  .form-unit .tab { flex: 1; }
  .form-unit .tabs-pill { flex: 1; }
  .form-unit .wsc-project-select { width: 100%; }
}
@container (max-width: 480px) {
  .form-unit { align-items: stretch; flex-direction: column; gap: var(--sp-1); }
  .form-unit .tab { padding: 4px; }
  .period-tabs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .date-unit :deep(.wsc-date-sub .btn) { padding: 0 6px; }
  .date-unit :deep(.wsc-date-sub) { gap: 5px; }
  .date-unit :deep(.wsc-date-sub .date-trigger) { width: 9.7em; padding: 0 6px; }
}
@container (max-width: 355px) {
  .date-unit :deep(.day-nav) { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .date-unit :deep(.day-nav .date-trigger) { grid-row: 1; grid-column: 1 / -1; width: 100%; }
  .date-unit :deep(.custom-range) { display: grid; grid-template-columns: minmax(0, 1fr); }
  .date-unit :deep(.custom-range .date-trigger) { width: 100%; }
}
</style>
