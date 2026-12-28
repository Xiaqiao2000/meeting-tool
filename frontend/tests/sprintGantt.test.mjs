import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'
import * as builder from '../src/utils/sprintDragBuilder.ts'
import {
  computeBarGeometry,
  computeTimelineWindow,
  dateOffsetPx,
  defaultExpandedGroupIds,
  formatTargetDelta,
  groupItemsByPersonDedup,
  riskMeta
} from '../src/utils/sprintGantt.ts'
import {
  addAllOverdueToDraft,
  diffDraftToPatches,
  dropPayloadIntoDraft,
  initDraftFromCandidates,
  removeChipFromDraft,
  reorderDraftProjects
} from '../src/utils/sprintDragBuilder.ts'

function makeItem(overrides = {}) {
  return {
    id: 'todo-1',
    raw_id: 1,
    dedup_key: 'todo:1',
    item_kind: 'todo',
    project_id: 1,
    project_name: '核心发布',
    group_id: 'm-1',
    group_title: '一期',
    milestone_id: 1,
    event_id: null,
    plan: null,
    title: '压测验证',
    assignee: 'alice',
    assignee_name: '张三',
    priority: 'high',
    status: 'doing',
    done: false,
    start_date: '2026-12-22',
    end_date: '2026-12-28',
    visual_start_date: '2026-12-22',
    visual_end_date: '2026-12-28',
    has_schedule: true,
    block_reason: '',
    jira_key: null,
    jira_status: '',
    completed_at: null,
    created_at: null,
    version: 1,
    can_edit: true,
    can_toggle: true,
    risk_level: 'green',
    risk_reasons: [],
    overdue_days: 0,
    daily_bucket: 'today',
    assignee_overloaded: false,
    assignee_load_count: 1,
    ...overrides
  }
}

function makeProject(id, groups, overrides = {}) {
  return {
    id,
    name: `项目-${id}`,
    group_id: 1,
    group_name: '开发类',
    group_kind: 'standard',
    status: 'active',
    archived: false,
    reporter: 'sre',
    reporter_name: 'SRE',
    followers: ['alice'],
    start_date: '2026-12-20',
    end_date: '2027-01-10',
    sprint_active: true,
    sprint_target_date: '2027-01-05',
    target_date: '2027-01-05',
    days_to_target: 10,
    risk: '',
    version: 1,
    can_manage: true,
    project_risk: 'green',
    stats: {
      total: 1, open: 1, done: 0, red: 0, orange: 0, yellow: 0, green: 1,
      overdue: 0, blocked: 0, unscheduled: 0, completion_pct: 0
    },
    groups,
    ...overrides
  }
}

test('跨月甘特时间窗口包含今日基准线、月份分段与最小宽度', () => {
  const proj = makeProject(1, [{
    id: 'm-1', kind: 'milestone', raw_id: 1, title: '跨年节点',
    assignee: null, assignee_name: '', start_date: '2026-12-25', end_date: '2027-01-04',
    occurred_at: null, level: '', system: '', jira_key: null, report_stage: '',
    shared_project_count: 1,
    stats: { total: 1, open: 1, done: 0, red: 0, orange: 0, yellow: 0, green: 1, overdue: 0, blocked: 0, unscheduled: 0, completion_pct: 0 },
    items: [makeItem({ visual_start_date: '2026-12-25', visual_end_date: '2027-01-04' })]
  }])

  const win = computeTimelineWindow([proj], '2026-12-26', 'day')
  assert.equal(win.dayWidthPx, 36)
  assert.ok(win.totalDays >= 18)
  assert.ok(win.todayOffsetPx !== null && win.todayOffsetPx > 0)
  assert.equal(win.months.length, 2)
  assert.equal(win.months[0].label, '2026年12月')
  assert.equal(win.months[1].label, '2027年1月')

  const targetX = dateOffsetPx('2027-01-05', win.startIso, win.totalDays, win.dayWidthPx, 'end')
  assert.ok(targetX !== null && targetX > win.todayOffsetPx)
})

test('逾期任务渲染计划甘特条以及延伸至今日的红色逾期拖尾条', () => {
  const bar = computeBarGeometry(
    '2026-12-20',
    '2026-12-23',
    '2026-12-18',
    20,
    36,
    '2026-12-26',
    true
  )
  assert.ok(bar !== null)
  assert.equal(bar.leftPx, 2 * 36 + 2)
  assert.equal(bar.widthPx, 4 * 36 - 4)
  assert.equal(bar.overdueLeftPx, 6 * 36)
  assert.equal(bar.overdueWidthPx, 3 * 36 - 2)
})

test('缺日期任务不生成甘特条；正常任务不生成逾期拖尾', () => {
  const missing = computeBarGeometry(null, null, '2026-12-20', 20, 36, '2026-12-26', false)
  assert.equal(missing, null)

  const normal = computeBarGeometry('2026-12-25', '2026-12-29', '2026-12-20', 20, 36, '2026-12-26', false)
  assert.ok(normal !== null)
  assert.equal(normal.overdueLeftPx, null)
  assert.equal(normal.overdueWidthPx, 0)
})

test('按人视图跨项目共享事件严格去重并保留最高风险等级', () => {
  const sharedLow = makeItem({
    id: 'fix-1-10-99', raw_id: 99, dedup_key: 'fix:99', item_kind: 'short_remediation',
    project_id: 1, plan: 'short', risk_level: 'yellow', overdue_days: 0,
    assignee: 'bob', assignee_name: '李四', assignee_overloaded: true, assignee_load_count: 4
  })
  const sharedHigh = makeItem({
    id: 'fix-2-11-99', raw_id: 99, dedup_key: 'fix:99', item_kind: 'short_remediation',
    project_id: 2, plan: 'short', risk_level: 'red', overdue_days: 2,
    assignee: 'bob', assignee_name: '李四', assignee_overloaded: true, assignee_load_count: 4
  })
  const p1 = makeProject(1, [{
    id: 'e-10', kind: 'event', raw_id: 10, title: '支付故障',
    assignee: null, assignee_name: '', start_date: null, end_date: null,
    occurred_at: null, level: 'P1', system: 'CORE-PAY', jira_key: 'INC-1', report_stage: 'published',
    shared_project_count: 2,
    stats: { total: 1, open: 1, done: 0, red: 0, orange: 0, yellow: 1, green: 0, overdue: 0, blocked: 0, unscheduled: 0, completion_pct: 0 },
    items: [sharedLow]
  }], { group_kind: 'events' })
  const p2 = makeProject(2, [{
    id: 'e-11', kind: 'event', raw_id: 11, title: '支付故障',
    assignee: null, assignee_name: '', start_date: null, end_date: null,
    occurred_at: null, level: 'P1', system: 'CORE-PAY', jira_key: 'INC-1', report_stage: 'published',
    shared_project_count: 2,
    stats: { total: 1, open: 1, done: 0, red: 1, orange: 0, yellow: 0, green: 0, overdue: 1, blocked: 0, unscheduled: 0, completion_pct: 0 },
    items: [sharedHigh]
  }], { group_kind: 'events' })

  const people = groupItemsByPersonDedup([p1, p2], { onlyRisk: true })
  assert.equal(people.length, 1)
  assert.equal(people[0].assignee, 'bob')
  assert.equal(people[0].items.length, 1)
  assert.equal(people[0].items[0].risk_level, 'red')
  assert.equal(people[0].overloaded, true)
})

test('智能展开策略优先展开含红橙风险的分组，并格式化目标日差值', () => {
  const gClean = {
    id: 'm-1', kind: 'milestone', raw_id: 1, title: '正常里程碑',
    assignee: null, assignee_name: '', start_date: null, end_date: null,
    occurred_at: null, level: '', system: '', jira_key: null, report_stage: '',
    shared_project_count: 1,
    stats: { total: 1, open: 1, done: 0, red: 0, orange: 0, yellow: 0, green: 1, overdue: 0, blocked: 0, unscheduled: 0, completion_pct: 0 },
    items: [makeItem()]
  }
  const gRisk = {
    ...gClean, id: 'm-2', raw_id: 2, title: '风险里程碑',
    stats: { ...gClean.stats, red: 1, green: 0 }
  }
  const expanded = defaultExpandedGroupIds([makeProject(1, [gClean, gRisk])])
  assert.ok(expanded.has('1:m-2'))
  assert.ok(!expanded.has('1:m-1'))
  assert.equal(formatTargetDelta(-3), '超目标 3 天')
  assert.equal(formatTargetDelta(0), '今日冲刺截止')
  assert.equal(formatTargetDelta(5), '距目标 5 天')
  assert.equal(riskMeta('orange').shortLabel, '阻塞')
})

test('拖拉拽编排支持拖入子事件短期里程碑、单条待办、排序及最小变更补丁', () => {
  const candidates = [
    {
      id: 1, name: '12月事件管理', group_id: 1, group_name: '事件维护', group_kind: 'events',
      status: 'active', start_date: null, end_date: '2026-12-31',
      sprint_active: false, sprint_target_date: null, sprint_scope: {},
      reporter: 'sre', reporter_name: '张工', can_manage: true, version: 3,
      scope_options: [
        {
          id: 10, kind: 'event', title: '支付热点击穿', jira_key: 'INC-10', level: 'P1',
          meta: '2026-12-18', open_count: 3, total_count: 3, overdue_count: 1,
          plans: [
            {
              plan: 'short', label: '短期整改', open_count: 2, total_count: 2, overdue_count: 1,
              tasks: [
                { id: 101, title: '热点分片', plan: 'short', assignee_name: '李工', end_date: '2026-12-20', done: false, overdue: true, blocked: false },
                { id: 102, title: '临时限流', plan: 'short', assignee_name: '王工', end_date: '2026-12-27', done: false, overdue: false, blocked: false }
              ]
            },
            {
              plan: 'long', label: '长期整改', open_count: 1, total_count: 1, overdue_count: 0,
              tasks: [
                { id: 103, title: '架构解耦', plan: 'long', assignee_name: '李工', end_date: '2027-01-10', done: false, overdue: false, blocked: false }
              ]
            }
          ],
          tasks: []
        }
      ]
    },
    {
      id: 2, name: '统一调度平台', group_id: 2, group_name: '开发类', group_kind: 'standard',
      status: 'active', start_date: null, end_date: '2027-01-15',
      sprint_active: false, sprint_target_date: null, sprint_scope: {},
      reporter: 'sre', reporter_name: '张工', can_manage: true, version: 5,
      scope_options: [
        {
          id: 20, kind: 'milestone', title: '一期底座', jira_key: null, level: '',
          meta: '2026-12-01 ~ 2026-12-30', open_count: 2, total_count: 2, overdue_count: 1,
          plans: [],
          tasks: [
            { id: 201, title: '核心压测', plan: null, assignee_name: '李工', end_date: '2026-12-22', done: false, overdue: true, blocked: false }
          ]
        }
      ]
    }
  ]

  let draft = initDraftFromCandidates(candidates)
  assert.equal(draft.length, 0)

  // Drop single task 101, then drop parent short stage -> supersedes task 101 cleanly
  draft = dropPayloadIntoDraft(draft, candidates, { kind: 'remediation_task', projectId: 1, eventId: 10, taskId: 101 })
  assert.equal(draft[0].taskPairs.length, 1)
  draft = dropPayloadIntoDraft(draft, candidates, { kind: 'event_plan', projectId: 1, eventId: 10, plan: 'short' })
  assert.equal(draft[0].taskPairs.length, 0)
  assert.deepEqual(draft[0].eventPlans, [{ event_id: 10, plan: 'short' }])

  // Drop single todo 201 from standard project and reorder project 2 before project 1
  draft = dropPayloadIntoDraft(draft, candidates, { kind: 'todo', projectId: 2, todoId: 201 })
  draft = reorderDraftProjects(draft, 2, 1)
  assert.deepEqual(draft.map((d) => d.projectId), [2, 1])

  const patches = diffDraftToPatches(draft, candidates)
  assert.equal(patches.length, 2)
  const p2 = patches.find((p) => p.projectId === 2)
  const p1 = patches.find((p) => p.projectId === 1)
  assert.deepEqual(p2.sprint_scope, { order: 0, todo_ids: [201] })
  assert.deepEqual(p1.sprint_scope, { order: 1, event_plans: [{ event_id: 10, plan: 'short' }] })

  // Removing last chip removes the project from panel
  draft = removeChipFromDraft(draft, { kind: 'todo', projectId: 2, todoId: 201 })
  assert.deepEqual(draft.map((d) => d.projectId), [1])

  // One-click add all overdue pulls in overdue milestone #20
  draft = addAllOverdueToDraft(draft, candidates)
  assert.equal(draft.length, 2)
  assert.deepEqual(draft.find((d) => d.projectId === 2).milestoneIds, [20])

  // Full-project selection is preserved by addAllOverdueToDraft
  draft = dropPayloadIntoDraft(draft, candidates, { kind: 'project', projectId: 2 })
  assert.equal(draft.find((d) => d.projectId === 2).fullProject, true)
  draft = addAllOverdueToDraft(draft, candidates)
  assert.equal(draft.find((d) => d.projectId === 2).fullProject, true)

  // Stale deleted IDs are scrubbed during initDraftFromCandidates & preserveOrder keeps existing order
  const staleCand = {
    ...candidates[1],
    sprint_active: true,
    sprint_scope: { milestone_ids: [20, 99999], todo_ids: [88888], order: 4 }
  }
  const cleanDraft = initDraftFromCandidates([staleCand])
  assert.deepEqual(cleanDraft[0].milestoneIds, [20])
  assert.deepEqual(cleanDraft[0].todoIds, [])
  const preservedPatches = diffDraftToPatches(cleanDraft, [staleCand], { preserveOrder: true })
  assert.equal(preservedPatches.length, 1)
  assert.deepEqual(preservedPatches[0].sprint_scope, { order: 4, milestone_ids: [20] })
})

function candidate(overrides = {}) {
  return {
    id: 1, version: 4, can_manage: true, group_kind: 'standard',
    sprint_active: true, sprint_target_date: '2026-12-31',
    sprint_scope: { order: 7, todo_ids: [21] },
    scope_options: [{ id: 2, tasks: [{ id: 21 }, { id: 22 }] }],
    ...overrides
  }
}

test('选定项全部失效或移除最后一项时退出冲刺，保留目标日，不改只读项目与原整项目', () => {
  const candidates = [
    candidate({ scope_options: [] }),
    candidate({ id: 2, group_kind: 'events', sprint_scope: {
      event_ids: [80], event_plans: [{ event_id: 81, plan: 'short' }], task_ids: [{ event_id: 82, task_id: 90 }]
    }, scope_options: [] }),
    candidate({ id: 3, can_manage: false, scope_options: [] }),
    candidate({ id: 4, sprint_scope: { order: 9 } }),
    candidate({ id: 5 })
  ]
  const draft = removeChipFromDraft(initDraftFromCandidates(candidates), { kind: 'todo', projectId: 5, todoId: 21 })
  assert.deepEqual(draft.map(d => d.projectId), [4])
  assert.equal(draft[0].fullProject, true)
  assert.deepEqual(diffDraftToPatches(draft, candidates), [1, 2, 5].map(projectId => ({
    projectId, version: 4, sprint_active: false, sprint_target_date: '2026-12-31', sprint_scope: {}
  })))
})

test('全局编排清理部分失效范围，保留有效子项及原项目顺序', () => {
  const candidates = [
    candidate({ sprint_scope: { order: 7, milestone_ids: [999], todo_ids: [21, 999] } }),
    candidate({ id: 2, group_kind: 'events', sprint_scope: {
      order: 2, event_ids: [70, 71], event_plans: [{ event_id: 72, plan: 'short' }],
      task_ids: [{ event_id: 72, task_id: 90 }, { event_id: 72, task_id: 91 }]
    }, scope_options: [{ id: 71 }, { id: 72, plans: [{ plan: 'long', tasks: [{ id: 91 }] }] }] })
  ]
  const draft = initDraftFromCandidates(candidates)
  assert.deepEqual(draft.map(d => d.projectId), [2, 1])
  assert.deepEqual(diffDraftToPatches(draft, candidates).map(p => p.sprint_scope), [
    { order: 7, todo_ids: [21] },
    { order: 2, event_ids: [71], task_ids: [{ event_id: 72, task_id: 91 }] }
  ])
})

class Conflict extends Error {
  status = 409
}

// 直接运行组件 setup，保留 Vue 响应式和生命周期，接口只使用内存数据。
function mountSprint(t, path, initial, api) {
  const props = vue.reactive(initial)
  const emitted = []
  const store = { emitLiveSync() {}, onLiveSync() {}, toast() {}, notifyError(err) { throw err } }
  const modules = {
    vue, '@/api/client': { api, ApiError: Conflict }, '@/utils/sprintDragBuilder': builder,
    '@/stores/app': { useAppStore: () => store }
  }
  const source = readFileSync(new URL('../src/' + path + '.vue', import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id: 'sprint' })
  const { outputText } = ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const exports = {}
  runInNewContext(outputText, { exports, require: id => modules[id] ?? {}, window: { addEventListener() {}, removeEventListener() {} } })
  let vm
  const app = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} }).createApp({
    setup() {
      vm = exports.default.setup(props, { expose() {}, emit: name => emitted.push(name) })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  return { vm, props, emitted }
}

test('看板未加载或加载失败时不能打开编排', async t => {
  const { vm } = mountSprint(t, 'views/sprints/SprintWarRoomView', {}, {
    getSprintBoard: async () => { throw new Error('加载失败') }
  })
  vm.openBuilder()
  assert.equal(vm.builderOpen.value, false)
  await vue.nextTick()
  vm.openBuilder()
  assert.equal(vm.builderOpen.value, false)
})

test('空列表打开后收到数据、编辑中刷新或失去权限，均不能把旧草稿写入新版本', async t => {
  const calls = []
  const { vm, props } = mountSprint(t, 'components/SprintDragBuilderModal', { open: true, candidates: [] }, {
    updateProject: async (id, patch) => { calls.push(patch); return { version: patch.version + 1 } }
  })
  props.candidates = [candidate()]
  await vue.nextTick()
  await vm.handleApply()
  assert.equal(calls.length, 0)
  for (const changed of [candidate({ version: 5, sprint_scope: { order: 7, todo_ids: [22] } }), candidate({ can_manage: false })]) {
    props.open = false
    props.candidates = [candidate()]
    await vue.nextTick()
    props.open = true
    await vue.nextTick()
    vm.handleClearPanel()
    props.candidates = [changed]
    await vue.nextTick()
    await vm.handleApply()
    assert.equal(calls.length, 0)
  }
})

test('编排保存中途冲突时仅推进已保存的项目，保留未完成变更并阻止旧版本重试', async t => {
  const calls = []
  const { vm, props, emitted } = mountSprint(t, 'components/SprintDragBuilderModal', {
    open: true, candidates: [candidate(), candidate({ id: 2 })]
  }, {
    updateProject: async (id, patch) => {
      calls.push([id, patch.version])
      if (id === 2) throw new Conflict('版本冲突')
      return { version: patch.version + 1 }
    }
  })
  vm.handleClearPanel()
  await vm.handleApply()
  assert.deepEqual(emitted, ['conflict'])
  assert.deepEqual(vm.pendingPatches.value.map(p => p.projectId), [2])
  assert.equal(props.candidates[0].version, 4)
  props.candidates = [candidate({ version: 5, sprint_active: false }), candidate({ id: 2, version: 5 })]
  await vue.nextTick()
  await vm.handleApply()
  assert.deepEqual(calls, [[1, 4], [2, 4]])
})

test('任务冲突保留草稿，重复保存不再提交旧版本，重开使用最新版本', async t => {
  const versions = []
  const { vm, props, emitted } = mountSprint(t, 'components/SprintTaskEditModal', { open: true, item: makeItem({ version: 1, can_edit: true }) }, {
    updateTodo: async (id, patch) => {
      versions.push(patch.version)
      if (patch.version === 1) throw new Conflict('版本冲突')
    }
  })
  vm.form.block_reason = '待核对'
  await vm.handleSave()
  await vm.handleSave()
  assert.equal(vm.form.block_reason, '待核对')
  assert.deepEqual(versions, [1])
  assert.deepEqual(emitted, ['conflict'])
  props.open = false
  await vue.nextTick()
  props.item = makeItem({ version: 2, can_edit: true })
  props.open = true
  await vue.nextTick()
  await vm.handleSave()
  assert.deepEqual(versions, [1, 2])
})

test('全局和单项目风险编辑均保留草稿，刷新后禁止覆盖新版本，重新编辑读取新内容', async t => {
  for (const global of [true, false]) {
    let project = candidate({ risk: '旧内容', groups: [] })
    const calls = []
    const { vm } = mountSprint(t, global ? 'views/sprints/SprintWarRoomView' : 'views/projects/ProjectSprintPanel', { projectId: 1 }, {
      getSprintBoard: async () => ({ projects: [project] }),
      updateProject: async (id, patch) => calls.push(patch)
    })
    const refresh = global ? vm.loadBoard : vm.loadPanel
    const edit = () => global ? vm.startEditRisk(project) : vm.toggleRisk()
    const save = () => global ? vm.saveProjectRisk(project) : vm.saveRisk()
    await refresh()
    edit()
    vm.riskDraft.value = '未保存'
    project = { ...project, version: 5, risk: '新内容' }
    await refresh(true)
    await save()
    assert.equal(vm.riskDraft.value, '未保存')
    assert.equal(calls.length, 0)
    edit()
    edit()
    assert.equal(vm.riskDraft.value, '新内容')
    await save()
    assert.equal(calls[0].version, 5)
  }
})

test('按人去重保留更高编辑权限、仅看风险保留未排期项、过滤过期已完成项', () => {
  const sharedReadOnly = makeItem({
    id: 'fix-1-10-50', raw_id: 50, dedup_key: 'fix:50', item_kind: 'short_remediation',
    project_id: 1, risk_level: 'red', can_edit: false, can_toggle: true, assignee: 'alice'
  })
  const sharedEditable = makeItem({
    id: 'fix-2-11-50', raw_id: 50, dedup_key: 'fix:50', item_kind: 'short_remediation',
    project_id: 2, risk_level: 'red', can_edit: true, can_toggle: true, assignee: 'alice'
  })
  const unscheduledOpen = makeItem({
    id: 'todo-60', raw_id: 60, dedup_key: 'todo:60', risk_level: 'green',
    has_schedule: false, end_date: null, visual_end_date: null, assignee: 'alice'
  })
  const oldDone = makeItem({
    id: 'todo-61', raw_id: 61, dedup_key: 'todo:61', risk_level: 'done',
    done: true, status: 'done', daily_bucket: 'done', assignee: 'alice'
  })
  const p1 = makeProject(1, [{
    id: 'e-10', kind: 'event', raw_id: 10, title: '事件1', assignee: null, assignee_name: '',
    start_date: null, end_date: null, occurred_at: null, level: 'P1', system: '', jira_key: 'INC-1',
    report_stage: 'published', shared_project_count: 2,
    stats: { total: 3, open: 2, done: 1, red: 1, orange: 0, yellow: 0, green: 1, overdue: 0, blocked: 0, unscheduled: 1, completion_pct: 33 },
    items: [sharedReadOnly, unscheduledOpen, oldDone]
  }])
  const p2 = makeProject(2, [{
    id: 'e-11', kind: 'event', raw_id: 11, title: '事件2', assignee: null, assignee_name: '',
    start_date: null, end_date: null, occurred_at: null, level: 'P1', system: '', jira_key: 'INC-1',
    report_stage: 'published', shared_project_count: 2,
    stats: { total: 1, open: 1, done: 0, red: 1, orange: 0, yellow: 0, green: 0, overdue: 0, blocked: 0, unscheduled: 0, completion_pct: 0 },
    items: [sharedEditable]
  }])
  const people = groupItemsByPersonDedup([p1, p2], { onlyRisk: true, includeDone: true })
  assert.equal(people.length, 1)
  assert.equal(people[0].items.length, 2)
  assert.equal(people[0].items.find((i) => i.dedup_key === 'fix:50').can_edit, true)
  assert.ok(people[0].items.some((i) => i.dedup_key === 'todo:60'))
  assert.ok(!people[0].items.some((i) => i.dedup_key === 'todo:61'))
})
