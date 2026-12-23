import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import ts from 'typescript'
import * as pagination from '../src/composables/useClientPagination.ts'
import * as dateFilter from '../src/utils/dateRangeFilter.ts'
import * as format from '../src/utils/format.ts'
import * as workItemStatus from '../src/utils/workItemStatus.ts'

function compile(relPath, id) {
  const source = readFileSync(new URL(relPath, import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id })
  return ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
}

const singleCode = compile('../src/views/projects/ProjectSingleAnalyticsPanel.vue', 'single-analytics')
const crossCode = compile('../src/views/projects/ProjectAnalyticsPanel.vue', 'cross-analytics')

class MockApiError extends Error {
  constructor(message, status = 500) {
    super(message)
    this.status = status
  }
}

function flush() {
  return new Promise((resolve) => setImmediate(resolve))
}

test('ProjectSingleAnalyticsPanel：同名事件不合并、优先用 milestone_title、区分历史待办且图例筛选口径一致', async (t) => {
  const today = dateFilter.beijingTodayIso()
  const items = [
    // 同名事件 #101 与 #102
    {
      id: 1,
      item_kind: 'short_remediation',
      project_id: 10,
      event_id: 101,
      event_title: '核心支付超时',
      title: '核查线程池',
      assignee: 'u1',
      assignee_name: '张三',
      status: 'open',
      priority: 'high',
      end_date: '2020-01-01',
      overdue: true,
      block_reason: '等待审批'
    },
    {
      id: 2,
      item_kind: 'long_remediation',
      project_id: 10,
      event_id: 102,
      event_title: '核心支付超时',
      title: '补充熔断',
      assignee: 'u1',
      assignee_name: '张三',
      status: 'open',
      priority: 'medium',
      end_date: today,
      overdue: false,
      block_reason: '依赖下游'
    },
    {
      id: 3,
      item_kind: 'long_remediation',
      project_id: 10,
      event_id: 102,
      event_title: '核心支付超时',
      title: '监控校准',
      assignee: 'u2',
      assignee_name: '李四',
      status: 'open',
      priority: 'low',
      end_date: today,
      overdue: false,
      block_reason: ''
    },
    // 切组前遗留的普通待办（带 milestone_title）
    {
      id: 1,
      item_kind: 'todo',
      project_id: 10,
      milestone_id: 9,
      milestone_title: '旧阶段一',
      title: '历史清理任务',
      assignee: 'u2',
      assignee_name: '李四',
      status: 'open',
      priority: 'medium',
      end_date: null,
      overdue: false,
      block_reason: ''
    }
  ]

  const store = {
    state: { user: { id: 'u1' } },
    isArchivedProject: () => false,
    personName: (id) => id
  }
  const api = { listWorkItems: async () => items }
  const modules = {
    vue,
    '@/api/client': { api, ApiError: MockApiError },
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useClientPagination': pagination,
    '@/utils/dateRangeFilter': dateFilter,
    '@/utils/format': format,
    '@/utils/workItemStatus': workItemStatus
  }
  const exports = {}
  runInNewContext(singleCode, { exports, require: (id) => modules[id] ?? {} })

  const props = vue.reactive({
    project: { id: 10, name: '支付事件组', group_kind: 'events', status: 'active', milestones: [] },
    compact: false
  })
  let vm
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      vm = exports.default.setup(props, { expose() {}, emit() {} })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await flush()

  // 1) 同名事件 #101 和 #102 必须拆成两个独立分桶并加 ID 区分，遗留待办不再叫「未归属事件」
  assert.equal(vm.groupBuckets.value.length, 3)
  const keys = vm.groupBuckets.value.map((b) => b.key)
  assert.ok(keys.includes('ev:101'))
  assert.ok(keys.includes('ev:102'))
  assert.ok(keys.includes('legacy:9'))
  const ev101 = vm.groupBuckets.value.find((b) => b.key === 'ev:101')
  const legacy = vm.groupBuckets.value.find((b) => b.key === 'legacy:9')
  assert.match(ev101.name, /核心支付超时.*#101/)
  assert.equal(legacy.name, '历史里程碑：旧阶段一')

  // 2) 点击堆叠条「阻塞中」(blocked_only) 与「临期」(due_soon_only) 筛选条数与图例计数完全一致
  const blockedSeg = vm.distributionSegments.value.find((s) => s.key === 'blocked_only')
  const dueSoonSeg = vm.distributionSegments.value.find((s) => s.key === 'due_soon_only')
  assert.equal(blockedSeg.count, 1) // 只有 id=2（未逾期但阻塞），id=1 归入已逾期
  assert.equal(dueSoonSeg.count, 1) // 只有 id=3（未逾期未阻塞但今日到期）
  vm.statusFilter.value = 'blocked_only'
  assert.equal(vm.filteredItems.value.length, blockedSeg.count)
  assert.equal(vm.filteredItems.value[0].id, 2)
  vm.statusFilter.value = 'due_soon_only'
  assert.equal(vm.filteredItems.value.length, dueSoonSeg.count)
  assert.equal(vm.filteredItems.value[0].id, 3)
})

test('ProjectAnalyticsPanel：刷新分析重建原地展开缓存、隔离用户切换竞态并暴露加载错误', async (t) => {
  let overviewRound = 0
  let workItemsRound = 0
  let failOverdue = false
  let failRem = false
  let pendingUserAResolve = null

  const store = {
    state: vue.reactive({ user: { id: 'user_a' }, groups: [], people: [] }),
    personName: (id) => id,
    onLiveSync: () => () => {},
    notifyError() {}
  }

  const api = {
    getAnalyticsOverview: async () => {
      overviewRound += 1
      return {
        as_of: '2026-12-23',
        projects: [{ id: 1, name: '项目A', health: 'risk', health_reasons: [], total: 2, done: 0, overdue: 1, blocked: 0, due_soon: 0, rate: 0, days_since_update: 15 }],
        health: { normal: 0, attention: 0, risk: 1, severe: 0 },
        trend: [],
        load: [{ assignee: 'u1', name: '张三', open: 1, overdue: 1, blocked: 0 }],
        overdue_distribution: [{ label: '1–3 天', count: 1 }],
        stale_projects: [{ id: 1, name: '项目A', days_since_update: 15 }],
        remediation: { total: 1, done: 0, rate: 0, short_total: 1, short_done: 0, long_total: 0, long_done: 0 },
        repeated_incidents: [{ title: '重复告警', count: 2, projects: [{ id: 1, name: '项目A' }] }],
        warnings: []
      }
    },
    listWorkItems: async (query) => {
      if (query.filter === 'overdue' && failOverdue) {
        throw new MockApiError('逾期接口超时', 503)
      }
      if (query.kind === 'short_remediation' && failRem) {
        throw new MockApiError('整改接口异常', 500)
      }
      if (query.assignee === 'slow_user') {
        return new Promise((resolve) => {
          pendingUserAResolve = resolve
        })
      }
      workItemsRound += 1
      return [
        {
          id: 10 + workItemsRound,
          item_kind: 'short_remediation',
          project_id: 1,
          event_id: 101,
          title: '故障101整改项' + workItemsRound,
          assignee: 'u1',
          status: 'open',
          overdue: true
        },
        {
          id: 20 + workItemsRound,
          item_kind: 'long_remediation',
          project_id: 1,
          event_id: 202,
          title: '无关故障202整改项' + workItemsRound,
          assignee: 'u1',
          status: 'open',
          overdue: false
        },
        {
          id: 10 + workItemsRound,
          item_kind: 'todo',
          project_id: 1,
          title: '普通遗留项' + workItemsRound,
          assignee: 'u1',
          status: 'open',
          overdue: false
        }
      ]
    }
  }

  const modules = {
    vue,
    '@/api/client': { api, ApiError: MockApiError },
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useClientPagination': pagination,
    '@/utils/format': format,
    '@/utils/workItemStatus': workItemStatus
  }
  const exports = {}
  runInNewContext(crossCode, { exports, require: (id) => modules[id] ?? {}, setTimeout, clearTimeout, AbortController })

  let vm
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      vm = exports.default.setup({}, { expose() {}, emit() {} })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await flush()

  // 1) 展开项目与重复故障后：带 event_ids 严格按 event_id 过滤不混入无关项；缺 event_ids 时明确标注项目范围并保留历史普通待办
  vm.toggleProjectExpand(1)
  await flush()
  const firstTitle = vm.projectTasksCache[1][0].title
  const scopedView = vm.incidentProjectTasksView({ id: 1, name: '项目A', event_ids: [101] })
  assert.equal(scopedView.scopedToEvents, true)
  assert.equal(scopedView.tasks.length, 1)
  assert.equal(scopedView.tasks[0].event_id, 101)

  const emptyScope = vm.incidentProjectTasksView({ id: 1, name: '项目A', event_ids: [] })
  assert.equal(emptyScope.scopedToEvents, true)
  assert.equal(emptyScope.tasks.length, 0)
  const fallbackView = vm.incidentProjectTasksView({ id: 1, name: '项目A' })
  assert.equal(fallbackView.scopedToEvents, false)
  assert.equal(fallbackView.tasks.length, 3)
  assert.equal(fallbackView.tasks.some((x) => x.item_kind === 'todo'), true)

  vm.toggleIncidentProjectExpand('重复告警', 1)
  assert.equal(vm.expandedIncidentView.value.tasks.length, 3)
  await vm.loadAnalytics(true)
  await flush()
  assert.equal(vm.expandedIncidentView.value.title, '重复告警')
  assert.notEqual(vm.projectTasksCache[1][0].title, firstTitle)

  // 2) 逾期和整改接口失败时不抛未捕获异常且记录明确错误，不误报暂无
  failOverdue = true
  await vm.toggleOverdueInline()
  assert.match(vm.overdueInlineError.value, /逾期接口超时/)
  failRem = true
  await vm.toggleRemediationInline('short_remediation')
  assert.match(vm.remediationInlineError.short_remediation, /整改接口异常/)

  // 3) 切换用户后，上一用户迟到的在途成员待办响应不能写入新会话缓存
  const inflight = vm.ensureMemberTasks('slow_user', true)
  store.state.user = { id: 'user_b' }
  await vue.nextTick()
  pendingUserAResolve([{ id: 999, item_kind: 'todo', project_id: 1, title: '旧账号隐私数据', assignee: 'slow_user', status: 'open' }])
  await inflight
  await flush()
  assert.equal(vm.memberTasksCache.slow_user, undefined)
})

test('workItemStatus 统一判定：北京时间口径、逾期标记或过期日期均算逾期、已完成优先', () => {
  const ref = '2026-12-23'
  // 已完成优先：即使带 overdue=true、历史截止日和阻塞原因，也一律不算逾期/阻塞/临期/正常推进
  const doneItem = {
    status: 'done',
    done: true,
    overdue: true,
    end_date: '2026-12-01',
    block_reason: '曾阻塞'
  }
  assert.equal(workItemStatus.isWorkItemDone(doneItem), true)
  assert.equal(workItemStatus.isWorkItemOverdue(doneItem, ref), false)
  assert.equal(workItemStatus.isWorkItemBlocked(doneItem), false)
  assert.equal(workItemStatus.isWorkItemDueSoon(doneItem, ref), false)
  assert.equal(workItemStatus.isWorkItemNormalOpen(doneItem, ref), false)

  // 未完成且 overdue=false 但日期早于北京时间今天 -> 仍判逾期
  const pastDueFalseFlag = { status: 'open', overdue: false, end_date: '2026-12-22' }
  assert.equal(workItemStatus.isWorkItemOverdue(pastDueFalseFlag, ref), true)
  assert.equal(workItemStatus.isWorkItemDueSoon(pastDueFalseFlag, ref), false)

  // 未完成且 overdue=true 但日期在未来 -> 逾期标记生效
  const flagOverdue = { status: 'open', overdue: true, end_date: '2026-12-25' }
  assert.equal(workItemStatus.isWorkItemOverdue(flagOverdue, ref), true)
  assert.equal(workItemStatus.isWorkItemDueSoon(flagOverdue, ref), false)

  // 临期窗口（0..3 天）与正常推进边界（第 4 天）
  const dueToday = { status: 'open', overdue: false, due_date: '2026-12-23' }
  const dueDay3 = { status: 'open', overdue: false, end_date: '2026-12-26' }
  const dueDay4 = { status: 'open', overdue: false, end_date: '2026-12-27' }
  assert.equal(workItemStatus.isWorkItemDueSoon(dueToday, ref), true)
  assert.equal(workItemStatus.isWorkItemDueSoon(dueDay3, ref), true)
  assert.equal(workItemStatus.isWorkItemDueSoon(dueDay4, ref), false)
  assert.equal(workItemStatus.isWorkItemNormalOpen(dueDay4, ref), true)

  // 堆叠条互斥谓词
  const overdueAndBlocked = { status: 'open', end_date: '2026-12-20', block_reason: '审批中' }
  const blockedAndDueSoon = { status: 'open', end_date: '2026-12-24', block_reason: '审批中' }
  assert.equal(workItemStatus.isWorkItemBlockedOnly(overdueAndBlocked, ref), false)
  assert.equal(workItemStatus.isWorkItemBlockedOnly(blockedAndDueSoon, ref), true)
  assert.equal(workItemStatus.isWorkItemDueSoonOnly(blockedAndDueSoon, ref), false)
  assert.equal(workItemStatus.isWorkItemDueSoonOnly(dueDay3, ref), true)
})
