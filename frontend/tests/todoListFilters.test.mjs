import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// 编译真实 TodoListView.vue 与 UnifiedDateFilterBar.vue，接口、路由与权限均在内存中合成模拟。
const compiled = new Map()
function load(path, modules = {}) {
  if (!compiled.has(path)) {
    const source = readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
    const code = path.endsWith('.vue')
      ? compileScript(parse(source).descriptor, { id: path.replace(/[^a-z0-9]/gi, '-'), inlineTemplate: true }).content
      : source
    compiled.set(path, ts.transpileModule(code, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
    }).outputText)
  }
  const exports = {}
  const localStorageMap = new Map()
  runInNewContext(compiled.get(path), {
    exports,
    require: id => modules[id] ?? { default: {} },
    AbortController,
    URL,
    setTimeout,
    clearTimeout,
    window: {
      innerWidth: 1440,
      history: {},
      localStorage: {
        getItem: k => localStorageMap.get(k) ?? null,
        setItem: (k, v) => localStorageMap.set(k, String(v)),
        removeItem: k => localStorageMap.delete(k)
      }
    },
    document: {
      documentElement: { clientWidth: 1440 },
      querySelector: () => null
    }
  })
  return exports
}

const dateRangeFilter = load('utils/dateRangeFilter.ts')
const formatMod = load('utils/format.ts')
const jiraActionsMod = load('utils/jiraActions.ts')
const paginationComposable = load('composables/useClientPagination.ts', { vue })
const navigationMod = load('router/navigation.ts')

const UnifiedDateFilterBarStub = { name: 'UnifiedDateFilterBar', setup: () => () => null }
const JiraSyncModalStub = { name: 'JiraSyncModal', setup: () => () => null }
const AiSummaryTriggerStub = { name: 'AiSummaryTrigger', setup: () => () => null }
const CompactPaginationStub = { name: 'CompactPagination', setup: () => () => null }
const JiraStatusStub = { name: 'JiraStatus', setup: () => () => null }
const AppModalStub = { name: 'AppModal', setup: () => () => null }
const TodoFormDrawerStub = { name: 'TodoFormDrawer', setup: () => () => null }
const TodoExcelImportModalStub = { name: 'TodoExcelImportModal', setup: () => () => null }
const ConfirmedDateTimeStub = { name: 'ConfirmedDateTime', setup: () => () => null }
const RouterLinkStub = {
  name: 'RouterLink',
  props: ['to'],
  setup(props, { slots }) {
    return () => vue.h('a', { href: typeof props.to === 'string' ? props.to : '#' }, slots.default?.())
  }
}

const RealUnifiedDateFilterBar = load('components/UnifiedDateFilterBar.vue', {
  vue,
  '@/components/ConfirmedDateTime.vue': { default: ConfirmedDateTimeStub },
  '@/utils/dateRangeFilter': dateRangeFilter
}).default

const renderer = vue.createRenderer({
  createComment: () => ({}),
  insert() {},
  remove() {},
  parentNode: () => ({}),
  nextSibling: () => null
})

function nodes(root) {
  if (!vue.isVNode(root) || root.type === vue.Comment) return []
  const list = [root]
  if (Array.isArray(root.children)) {
    for (const child of root.children) list.push(...nodes(child))
  } else if (root.children && typeof root.children === 'object') {
    for (const slot of Object.values(root.children)) {
      if (typeof slot === 'function') {
        try {
          const rendered = slot()
          if (Array.isArray(rendered)) {
            for (const c of rendered) list.push(...nodes(c))
          } else {
            list.push(...nodes(rendered))
          }
        } catch {
          // ignore unrenderable slots
        }
      }
    }
  }
  return list
}

const text = node =>
  nodes(node)
    .map(n => (typeof n.children === 'string' ? n.children : ''))
    .join('')
    .replace(/\s+/g, ' ')
    .trim()

function makeSyntheticItems() {
  return [
    {
      id: 101,
      item_kind: 'short_remediation',
      project_id: 10,
      project_name: '核心交易保障',
      milestone_id: 0,
      event_id: 21,
      event_title: '支付链路超时抖动',
      title: '排查支付网关连接池告警',
      description: '支付链路超时抖动',
      system: '  CORE_PAY  ',
      system_ids: ['COLLECTED_SYS_101'],
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-01',
      end_date: '2026-04-20',
      due_date: '2026-04-20',
      status: 'open',
      priority: 'high',
      block_reason: '',
      version: 3,
      jira_key: null,
      jira_status: '',
      sync_state: 'unlinked',
      sync_error: '',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    },
    {
      id: 102,
      item_kind: 'long_remediation',
      project_id: 10,
      project_name: '核心交易保障',
      milestone_id: 0,
      event_id: 22,
      event_title: '清算对账延迟',
      title: '改造异步批处理重试框架',
      description: '清算对账延迟',
      system: '清算网关',
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-02',
      end_date: '2026-05-15',
      due_date: '2026-05-15',
      status: 'doing',
      priority: 'medium',
      block_reason: '',
      version: 2,
      jira_key: null,
      jira_status: '',
      sync_state: 'unlinked',
      sync_error: '',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    },
    {
      id: 103,
      item_kind: 'short_remediation',
      project_id: 10,
      project_name: '核心交易保障',
      milestone_id: 0,
      event_id: 23,
      event_title: '手工记录的巡检异常',
      title: '补齐应急预案检查项',
      description: '手工记录的巡检异常',
      system: '   ',
      system_ids: ['COLLECTED_ONLY_99'],
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-03',
      end_date: '2026-04-25',
      due_date: '2026-04-25',
      status: 'open',
      priority: 'low',
      block_reason: '',
      version: 1,
      jira_key: null,
      jira_status: '',
      sync_state: 'unlinked',
      sync_error: '',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    },
    {
      id: 104,
      item_kind: 'short_remediation',
      project_id: 10,
      project_name: '核心交易保障',
      milestone_id: 0,
      event_id: 24,
      event_title: '日志采集堆积',
      title: '修复日志切分脚本',
      description: '日志采集堆积',
      system: 'LOG_BUS',
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-01',
      end_date: '2026-04-18',
      due_date: '2026-04-18',
      status: 'open',
      priority: 'medium',
      block_reason: '',
      version: 5,
      jira_key: null,
      jira_status: '',
      sync_state: 'failed',
      sync_error: '模拟超时',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    },
    {
      id: 201,
      item_kind: 'todo',
      project_id: 11,
      project_name: '季度运维演练',
      milestone_id: 31,
      milestone_title: '容灾切换验证',
      title: '完成双活演练手册评审',
      description: '常规项目待办任务',
      system: 'SHOULD_NOT_SHOW',
      system_ids: ['ORDINARY_COL_88'],
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-01',
      end_date: '2026-04-22',
      due_date: '2026-04-22',
      status: 'open',
      priority: 'medium',
      block_reason: '',
      version: 1,
      jira_key: null,
      jira_status: '',
      sync_state: 'unlinked',
      sync_error: '',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    },
    {
      id: 202,
      item_kind: 'todo',
      project_id: 11,
      project_name: '季度运维演练',
      milestone_id: 31,
      milestone_title: '容灾切换验证',
      title: '补录演练工单结果',
      description: '重试测试用普通待办',
      assignee: 'u1',
      assignee_name: '张三',
      start_date: '2026-04-01',
      end_date: '2026-04-19',
      due_date: '2026-04-19',
      status: 'open',
      priority: 'low',
      block_reason: '',
      version: 2,
      jira_key: null,
      jira_status: '',
      sync_state: 'failed',
      sync_error: '模拟失败',
      can_toggle: true,
      can_edit: true,
      can_create_jira: true
    }
  ]
}

async function mountTodoList(t, { query = {}, items = makeSyntheticItems() } = {}) {
  const route = vue.reactive({ path: '/todos', query: { ...query } })
  const calls = {
    listWorkItems: [],
    retryJira: [],
    submitRemediationJira: [],
    exportQueries: []
  }
  const ui = { route, calls, tree: null }

  const store = {
    state: vue.reactive({
      user: { id: 'u1', name: '张三', role: 'sre' },
      groups: [
        { id: 1, name: '常规项目', kind: 'standard', active: true, order: 1 },
        { id: 2, name: '事件维护', kind: 'events', active: true, order: 2 }
      ]
    }),
    selectableBusinessPeople: vue.computed(() => [
      { id: 'u1', name: '张三', role: 'sre', active: true }
    ]),
    personName: id => (id === 'u1' ? '张三' : id || '未分配'),
    isArchivedProject: () => false,
    involvesProject: () => true,
    canEditTodoInProject: () => true,
    canCompleteTodoInProject: () => true,
    canManageTodoJira: () => true,
    toast() {},
    notifyError(err) { throw err },
    emitLiveSync() {},
    onLiveSync: () => () => {}
  }

  const api = {
    todosTemplateUrl: () => '/api/todos/template',
    workItemsExportUrl: q => {
      calls.exportQueries.push({ ...q })
      const params = new URLSearchParams()
      for (const [k, v] of Object.entries(q)) {
        if (v !== undefined && v !== '') params.set(k, String(v))
      }
      return '/api/work-items/export?' + params.toString()
    },
    async listWorkItems(q) {
      calls.listWorkItems.push({ ...q })
      return structuredClone(items)
    },
    async listProjects() {
      return [
        { id: 10, name: '核心交易保障', group_id: 2, group_kind: 'events', status: 'active', reporter: 'u1', followers: [] },
        { id: 11, name: '季度运维演练', group_id: 1, group_kind: 'standard', status: 'active', reporter: 'u1', followers: [] }
      ]
    },
    async listMilestones() {
      return [{ id: 31, project_id: 11, title: '容灾切换验证', order: 1 }]
    },
    async retryJira(ids) {
      calls.retryJira.push([...ids])
      return ids.map(id => ({ todo_id: id, state: 'queued' }))
    },
    async submitRemediationJira(projectId, eventId, taskId, version, retry) {
      calls.submitRemediationJira.push({ projectId, eventId, taskId, version, retry })
      return { todo_id: taskId, state: 'queued' }
    }
  }

  const TodoListView = load('views/todos/TodoListView.vue', {
    vue,
    'vue-router': {
      RouterLink: RouterLinkStub,
      useRoute: () => route,
      useRouter: () => ({
        resolve: ({ path, query: q }) => {
          const sp = new URLSearchParams()
          for (const [k, v] of Object.entries(q || {})) {
            if (v !== undefined && v !== '') sp.set(k, String(v))
          }
          const qs = sp.toString()
          return { fullPath: qs ? `${path}?${qs}` : path }
        },
        replace: async ({ query: nextQ }) => {
          route.query = { ...nextQ }
        }
      })
    },
    '@/api/client': { api, ApiError: class extends Error { constructor(m, s) { super(m); this.status = s } } },
    '@/stores/app': { useAppStore: () => store },
    '@/stores/jiraCompletion': { confirmLinkedCompletion: async () => true },
    '@/router/navigation': navigationMod,
    '@/utils/dateRangeFilter': dateRangeFilter,
    '@/utils/format': formatMod,
    '@/utils/jiraActions': jiraActionsMod,
    '@/composables/useClientPagination': paginationComposable,
    '@/composables/useJiraStatusRefresh': { useJiraStatusRefresh() {} },
    '@/components/UnifiedDateFilterBar.vue': { default: UnifiedDateFilterBarStub },
    '@/components/JiraSyncModal.vue': { default: JiraSyncModalStub },
    '@/components/AiSummaryTrigger.vue': { default: AiSummaryTriggerStub },
    '@/components/CompactPagination.vue': { default: CompactPaginationStub },
    '@/components/JiraStatus.vue': { default: JiraStatusStub },
    '@/components/AppModal.vue': { default: AppModalStub },
    '@/views/projects/TodoFormDrawer.vue': { default: TodoFormDrawerStub },
    '@/views/todos/TodoExcelImportModal.vue': { default: TodoExcelImportModalStub }
  }).default

  const app = renderer.createApp({
    setup() {
      const render = TodoListView.setup({}, { expose() {}, emit() {} })
      return () => {
        ui.tree = render({}, [])
        return null
      }
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await setImmediate()
  await vue.nextTick()
  return ui
}

const findDateBar = ui => nodes(ui.tree).find(n => n.type === UnifiedDateFilterBarStub)
const dateBarModel = dateBar => dateBar.props['model-value'] ?? dateBar.props.modelValue
const plain = val => JSON.parse(JSON.stringify(val))
const findJiraModal = ui => nodes(ui.tree).find(n => n.type === JiraSyncModalStub)
const findAiTrigger = ui => nodes(ui.tree).find(n => n.type === AiSummaryTriggerStub)
const findTableRows = ui => {
  const tbody = nodes(ui.tree).find(n => n.type === 'tbody')
  return tbody ? nodes(tbody).filter(n => n.type === 'tr') : []
}
const findRowByKey = (ui, key) => findTableRows(ui).find(tr => tr.key === key)

test('TodoListView 复用 UnifiedDateFilterBar hover-popover 收起模式并完整绑定 dateFilter / onDateFilterChange', async t => {
  const ui = await mountTodoList(t)
  const dateBar = findDateBar(ui)
  assert.ok(dateBar, '应渲染 UnifiedDateFilterBar')
  assert.equal(dateBar.props.label, '任务日期')
  assert.ok(
    dateBar.props['hover-popover'] === '' || dateBar.props['hover-popover'] === true || dateBar.props.hoverPopover === true,
    '应启用 hover-popover 收起模式'
  )
  assert.ok(
    dateBar.props.compact === '' || dateBar.props.compact === true,
    '应启用 compact 属性'
  )
  assert.equal(dateBar.props['popover-align'] ?? dateBar.props.popoverAlign, 'right')
  assert.deepEqual(plain(dateBarModel(dateBar)), plain(dateRangeFilter.defaultDateFilterState()))
  assert.equal(typeof dateBar.props['onUpdate:modelValue'], 'function')

  // 收起按钮位于快捷筛选行右侧槽位中，不再作为独立整行 .mb-3 展开条存在
  const slot = nodes(ui.tree).find(n => n.props?.class?.includes?.('todo-date-filter-slot'))
  assert.ok(slot && nodes(slot).some(n => n.type === UnifiedDateFilterBarStub))
  assert.equal(dateBar.props.class, undefined)

  // 用真实 UnifiedDateFilterBar 挂载验证收起态 DOM 结构、激活态与单点清除 ×
  const emitted = []
  const barProps = vue.reactive({
    modelValue: { ...dateBarModel(dateBar) },
    label: dateBar.props.label,
    hoverPopover: true,
    popoverAlign: 'right',
    compact: true
  })
  let barTree
  const barApp = renderer.createApp({
    setup() {
      const render = RealUnifiedDateFilterBar.setup(barProps, {
        expose() {},
        emit(evt, payload) {
          if (evt === 'update:modelValue') {
            emitted.push(payload)
            barProps.modelValue = { ...payload }
          }
        }
      })
      return () => {
        barTree = render({}, [])
        return null
      }
    }
  })
  barApp.mount({})
  t.after(() => barApp.unmount())
  await vue.nextTick()

  assert.ok(nodes(barTree).some(n => n.props?.class === 'udb-popover-host'), '应以 popover 收起容器渲染')
  assert.equal(nodes(barTree).some(n => n.props?.class?.includes?.('unified-date-bar')), false, '不应渲染整行展开容器')
  const triggerBtn = nodes(barTree).find(n => n.type === 'button' && n.props?.class?.includes?.('udb-trigger-btn'))
  assert.ok(triggerBtn)
  assert.match(text(triggerBtn), /任务日期/)
  assert.match(text(triggerBtn), /全部/)

  // 在弹窗面板内切换口径 + 快捷周期，并验证单点清除 × 可直接还原
  const dateBySelect = nodes(barTree).find(n => n.type === 'select' && n.props?.['aria-label'] === '任务日期筛选口径')
  dateBySelect.props.onChange({ target: { value: 'due' } })
  await vue.nextTick()
  const weekPill = nodes(barTree).find(n => n.type === 'button' && text(n) === '本周')
  weekPill.props.onClick()
  await vue.nextTick()
  assert.equal(barProps.modelValue.dateBy, 'due')
  assert.equal(barProps.modelValue.preset, 'this_week')

  const clearBtn = nodes(barTree).find(n => n.type === 'button' && n.props?.class === 'udb-trigger-clear')
  assert.ok(clearBtn, '激活后应展示单点清除 × 按钮')
  clearBtn.props.onClick({ stopPropagation() {} })
  await vue.nextTick()
  assert.deepEqual(plain(emitted.at(-1)), plain(dateRangeFilter.defaultDateFilterState()))
})

test('日期筛选切换、自定义区间、未排期、导出与 AI 筛选参数、单点清除和重置全部保留', async t => {
  const ui = await mountTodoList(t)
  const initialCalls = ui.calls.listWorkItems.length

  // 1) 切换快捷周期（截止日期 · 本月）
  findDateBar(ui).props['onUpdate:modelValue']({
    dateBy: 'due',
    preset: 'this_month',
    customFrom: '',
    customTo: ''
  })
  await setImmediate()
  await vue.nextTick()

  assert.ok(ui.calls.listWorkItems.length > initialCalls, '切换日期后应重新拉取列表')
  const latestReq = ui.calls.listWorkItems.at(-1)
  assert.equal(latestReq.date_by, 'due')
  assert.ok(latestReq.date_from && latestReq.date_to)
  assert.equal(ui.route.query.date_by, 'due')
  assert.equal(ui.route.query.date_preset, 'this_month')

  const exportLink = nodes(ui.tree).find(n => n.type === 'a' && text(n) === '导出事项')
  assert.match(exportLink.props.href, /date_by=due/)
  const aiFilters = findAiTrigger(ui).props.filters
  assert.equal(aiFilters.date_by, 'due')
  assert.equal(aiFilters.date_from, latestReq.date_from)
  assert.equal(aiFilters.date_to, latestReq.date_to)

  // 2) 自定义起止日期
  findDateBar(ui).props['onUpdate:modelValue']({
    dateBy: 'created',
    preset: 'custom',
    customFrom: '2026-04-01',
    customTo: '2026-04-15'
  })
  await setImmediate()
  await vue.nextTick()

  assert.equal(ui.calls.listWorkItems.at(-1).date_by, 'created')
  assert.equal(ui.calls.listWorkItems.at(-1).date_from, '2026-04-01')
  assert.equal(ui.calls.listWorkItems.at(-1).date_to, '2026-04-15')
  assert.equal(ui.route.query.date_from, '2026-04-01')
  assert.equal(ui.route.query.date_to, '2026-04-15')

  // 3) 未排期模式（AI 参数不应带 date_from / date_to）
  findDateBar(ui).props['onUpdate:modelValue']({
    dateBy: 'unscheduled',
    preset: 'all',
    customFrom: '',
    customTo: ''
  })
  await setImmediate()
  await vue.nextTick()

  assert.equal(ui.calls.listWorkItems.at(-1).date_by, 'unscheduled')
  assert.equal(ui.calls.listWorkItems.at(-1).date_from, undefined)
  assert.equal(findAiTrigger(ui).props.filters.date_by, 'unscheduled')
  assert.equal(findAiTrigger(ui).props.filters.date_from, undefined)

  // 4) 重置按钮清空日期与 URL query 并触发重新加载
  const beforeResetCalls = ui.calls.listWorkItems.length
  const resetBtn = nodes(ui.tree).find(n => n.type === 'button' && text(n) === '重置')
  assert.ok(resetBtn)
  resetBtn.props.onClick()
  await setImmediate()
  await vue.nextTick()

  assert.deepEqual(plain(dateBarModel(findDateBar(ui))), plain(dateRangeFilter.defaultDateFilterState()))
  assert.equal(ui.route.query.date_by, undefined)
  assert.equal(ui.route.query.date_preset, undefined)
  assert.ok(ui.calls.listWorkItems.length > beforeResetCalls)
  assert.equal(ui.calls.listWorkItems.at(-1).date_by, undefined)

  // 5) 空结果态在日期筛选生效时仍识别 hasAnyFilter 并提供「重置全部筛选」按钮
  const emptyUi = await mountTodoList(t, { items: [] })
  assert.equal(nodes(emptyUi.tree).find(n => n.type === 'button' && text(n) === '重置全部筛选'), undefined)
  findDateBar(emptyUi).props['onUpdate:modelValue']({
    dateBy: 'due',
    preset: '7d',
    customFrom: '',
    customTo: ''
  })
  await setImmediate()
  await vue.nextTick()
  const resetAllBtn = nodes(emptyUi.tree).find(n => n.type === 'button' && text(n) === '重置全部筛选')
  assert.ok(resetAllBtn, '日期筛选生效时 hasAnyFilter 应为 true 并显示重置全部筛选按钮')
  resetAllBtn.props.onClick()
  await setImmediate()
  await vue.nextTick()
  assert.deepEqual(plain(dateBarModel(findDateBar(emptyUi))), plain(dateRangeFilter.defaultDateFilterState()))
})

test('按完成日期筛选时自动协调未完成快捷筛选与细分状态冲突（交互切换与 URL 初始化）', async t => {
  const ui = await mountTodoList(t)

  // 先选细分状态为 open，此时默认 quickFilter 为 pending
  const statusSelect = nodes(ui.tree).find(n => n.type === 'select' && n.props?.['aria-label'] === '按具体状态筛选')
  statusSelect.props['onUpdate:modelValue']('open')
  statusSelect.props.onChange()
  await setImmediate()
  await vue.nextTick()
  assert.equal(ui.route.query.status, 'open')

  // 切换到「完成日期 · 本月」，应将 quickFilter 协调为 all，并清除 open 状态冲突
  findDateBar(ui).props['onUpdate:modelValue']({
    dateBy: 'completed',
    preset: 'this_month',
    customFrom: '',
    customTo: ''
  })
  await setImmediate()
  await vue.nextTick()

  const allChip = nodes(ui.tree).find(n => n.type === 'button' && n.props?.class?.includes?.('chip') && text(n).startsWith('全部'))
  assert.equal(allChip.props['aria-pressed'], true, '完成日期口径应将未完成快捷筛选协调为全部')
  assert.equal(ui.route.query.status, undefined, '完成日期口径应清除 open/doing 状态筛选冲突')
  assert.equal(ui.route.query.date_by, 'completed')
  assert.equal(ui.calls.listWorkItems.at(-1).date_by, 'completed')

  // URL 深链接带 completed + status=doing 初始化也应自动协调
  const uiFromQuery = await mountTodoList(t, {
    query: {
      date_by: 'completed',
      date_preset: 'custom',
      date_from: '2026-03-01',
      date_to: '2026-03-31',
      status: 'doing'
    }
  })
  const allChip2 = nodes(uiFromQuery.tree).find(n => n.type === 'button' && n.props?.class?.includes?.('chip') && text(n).startsWith('全部'))
  assert.equal(allChip2.props['aria-pressed'], true)
  const statusSelect2 = nodes(uiFromQuery.tree).find(n => n.type === 'select' && n.props?.['aria-label'] === '按具体状态筛选')
  assert.equal(statusSelect2.dirs?.[0]?.value, '')
})

test('整改待办在列表副信息区展示 system 并支持按 system 检索，不误用采集 ID，普通待办不受影响', async t => {
  const ui = await mountTodoList(t)

  // 搜索框 placeholder 明确包含「系统」
  const searchInput = nodes(ui.tree).find(n => n.type === 'input' && n.props?.type === 'search')
  assert.ok(searchInput)
  assert.match(searchInput.props.placeholder, /系统/)

  // 1) 短期整改（有前后空格）-> 展示 trim 后的系统标签
  const row101 = findRowByKey(ui, 'short_remediation:101')
  assert.ok(row101)
  const sysTag101 = nodes(row101).find(n => n.props?.class?.includes?.('todo-sys-tag'))
  assert.ok(sysTag101, '有 system 的短期整改应展示 todo-sys-tag')
  assert.equal(text(sysTag101), 'CORE_PAY')

  // 2) 长期整改 -> 同样展示系统标签
  const row102 = findRowByKey(ui, 'long_remediation:102')
  assert.ok(row102)
  const sysTag102 = nodes(row102).find(n => n.props?.class?.includes?.('todo-sys-tag'))
  assert.ok(sysTag102, '有 system 的长期整改应展示 todo-sys-tag')
  assert.equal(text(sysTag102), '清算网关')

  // 3) system 为空白但带 system_ids 的整改 -> 不展示系统标签，绝不回退采集 ID
  const row103 = findRowByKey(ui, 'short_remediation:103')
  assert.ok(row103)
  assert.equal(nodes(row103).find(n => n.props?.class?.includes?.('todo-sys-tag')), undefined)
  assert.doesNotMatch(text(row103), /COLLECTED_ONLY_99/)

  // 4) 普通待办 -> 不展示系统标签，忽略任何异常携带的 system / system_ids
  const row201 = findRowByKey(ui, 'todo:201')
  assert.ok(row201)
  assert.equal(nodes(row201).find(n => n.props?.class?.includes?.('todo-sys-tag')), undefined)
  assert.doesNotMatch(text(row201), /SHOULD_NOT_SHOW|ORDINARY_COL_88/)

  // 5) 关键词按 system 检索（大小写不敏感）
  async function search(kw) {
    const inp = nodes(ui.tree).find(n => n.type === 'input' && n.props?.type === 'search')
    inp.props['onUpdate:modelValue'](kw)
    inp.props.onInput()
    await vue.nextTick()
  }

  await search('core_pay')
  assert.deepEqual(findTableRows(ui).map(r => r.key), ['short_remediation:101'])

  await search('清算网关')
  assert.deepEqual(findTableRows(ui).map(r => r.key), ['long_remediation:102'])

  // 绝不能通过采集 ID（system_ids）误检索命中
  await search('COLLECTED_ONLY_99')
  assert.equal(findTableRows(ui).length, 0)

  // 普通待办不受 system 检索影响
  await search('SHOULD_NOT_SHOW')
  assert.equal(findTableRows(ui).length, 0)

  // 普通待办仍可按标题/里程碑正常检索
  await search('容灾切换验证')
  assert.deepEqual(findTableRows(ui).map(r => r.key), ['todo:201', 'todo:202'])
})

test('单条转 Jira 正确向 JiraSyncModal 透传整改 system / eventSystem，普通待办与重试保持原逻辑', async t => {
  const ui = await mountTodoList(t)

  // 1) 有 system 的整改单条转 Jira
  const row101 = findRowByKey(ui, 'short_remediation:101')
  const jiraBtn101 = nodes(row101).find(n => n.type === 'button' && text(n) === '转 Jira')
  assert.ok(jiraBtn101)
  jiraBtn101.props.onClick()
  await vue.nextTick()

  let modal = findJiraModal(ui)
  assert.equal(modal.props.open, true)
  assert.deepEqual(plain(modal.props.remediation), {
    projectId: 10,
    eventId: 21,
    taskId: 101,
    version: 3,
    canRetry: true,
    eventSystem: 'CORE_PAY'
  })
  assert.equal(modal.props.todos.length, 1)
  assert.equal(modal.props.todos[0].id, 101)
  assert.equal(modal.props.todos[0].system, 'CORE_PAY')

  // 关闭弹窗
  modal.props.onClose()
  await vue.nextTick()
  assert.equal(findJiraModal(ui).props.open, false)

  // 2) 无 system（仅带 system_ids）的整改单条转 Jira -> 传空串，绝不回退采集 ID
  const row103 = findRowByKey(ui, 'short_remediation:103')
  const jiraBtn103 = nodes(row103).find(n => n.type === 'button' && text(n) === '转 Jira')
  jiraBtn103.props.onClick()
  await vue.nextTick()

  modal = findJiraModal(ui)
  assert.equal(modal.props.open, true)
  assert.equal(modal.props.remediation.eventSystem, '')
  assert.equal(modal.props.todos[0].system, undefined)

  modal.props.onClose()
  await vue.nextTick()

  // 3) 普通待办单条转 Jira -> remediation 为 undefined，不携带 system
  const row201 = findRowByKey(ui, 'todo:201')
  const jiraBtn201 = nodes(row201).find(n => n.type === 'button' && text(n) === '转 Jira')
  jiraBtn201.props.onClick()
  await vue.nextTick()

  modal = findJiraModal(ui)
  assert.equal(modal.props.open, true)
  assert.equal(modal.props.remediation, undefined)
  assert.equal(modal.props.todos.length, 1)
  assert.equal(modal.props.todos[0].id, 201)
  assert.equal(modal.props.todos[0].system, undefined)

  modal.props.onClose()
  await vue.nextTick()

  // 4) 失败项点击重试 -> 保持直接调用原重试接口，不弹 JiraSyncModal
  const row104 = findRowByKey(ui, 'short_remediation:104')
  const retryBtn104 = nodes(row104).find(n => n.type === 'button' && text(n) === '重试')
  assert.ok(retryBtn104)
  await retryBtn104.props.onClick()
  await setImmediate()
  assert.equal(findJiraModal(ui).props.open, false)
  assert.deepEqual(plain(ui.calls.submitRemediationJira), [
    { projectId: 10, eventId: 24, taskId: 104, version: 5, retry: true }
  ])

  const row202 = findRowByKey(ui, 'todo:202')
  const retryBtn202 = nodes(row202).find(n => n.type === 'button' && text(n) === '重试')
  assert.ok(retryBtn202)
  await retryBtn202.props.onClick()
  await setImmediate()
  assert.equal(findJiraModal(ui).props.open, false)
  assert.deepEqual(plain(ui.calls.retryJira), [[202]])
})
