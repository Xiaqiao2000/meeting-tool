import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// 编译真实详情页和分页组件，接口、权限与跨页通知均在内存中模拟。
const compiled = new Map()
function load(path, modules = {}, window = { history: {} }) {
  if (!compiled.has(path)) {
    const source = readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
    const code = path.endsWith('.vue')
      ? compileScript(parse(source).descriptor, { id: 'project', inlineTemplate: true }).content
      : source
    compiled.set(path, ts.transpileModule(code, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
    }).outputText)
  }
  const exports = {}
  runInNewContext(compiled.get(path), {
    exports, require: id => modules[id] ?? { default: {} }, AbortController, URL, setTimeout, clearTimeout,
    window, document: { querySelector: () => null }
  })
  return exports
}

const pagination = load('components/CompactPagination.vue', { vue })
const helpers = {
  vue,
  '@/components/CompactPagination.vue': pagination,
  '@/composables/useClientPagination': load('composables/useClientPagination.ts', { vue }),
  '@/router/navigation': load('router/navigation.ts'),
  '@/utils/dateRangeFilter': load('utils/dateRangeFilter.ts'),
  '@/utils/format': load('utils/format.ts'),
  '@/utils/jiraActions': load('utils/jiraActions.ts'),
  '@/stores/jiraCompletion': { confirmLinkedCompletion: async () => true }
}

const renderer = vue.createRenderer({
  createComment: () => ({}), insert() {}, remove() {}, parentNode: () => ({}), nextSibling: () => null
})

function todo(id, milestone_id, status = 'open', priority = 'medium') {
  return {
    id, milestone_id, status, priority, project_id: 1, title: '任务' + id, assignee: 'me', version: 1,
    completed_at: status === 'done' ? '2026-03-01T11:00:00+08:00' : null
  }
}

async function mount(t, { query = {}, groupKind = 'standard', milestoneCount = 3, todos = [
  todo(3, 1), todo(2, 1, 'done'), todo(4, 1, 'open', 'high'), todo(5, 2, 'done')
] } = {}) {
  const route = vue.reactive({ params: { id: '1' }, query })
  const ui = { updates: [], route, prompts: 0, allowDiscard: false }
  const browser = Object.assign(new EventTarget(), {
    history: {},
    confirm() { ui.prompts++; return ui.allowDiscard }
  })
  const project = {
    id: 1, group_kind: groupKind, name: '模拟项目', status: 'active', followers: ['me'], todos,
    milestones: Array.from({ length: milestoneCount }, (_, i) => ({
      id: i + 1, title: '里程碑' + (i + 1), order: i + 1
    }))
  }
  const store = {
    state: { user: { id: 'me' } },
    canEditTodoInProject: row => row.assignee === 'me',
    canCompleteTodoInProject: row => row.assignee === 'me',
    canEditProjectMeta: () => false, canDeleteProject: () => false, canManageProject: () => false,
    canCreateMilestone: () => false, canCreateTodoInProject: () => false, canDeleteTodoInProject: () => false,
    canCreateTodoJira: () => false, canManageTodoJira: () => false, isArchivedProject: () => false,
    groupName: () => '测试组', personName: id => id, toast() {}, emitLiveSync() {},
    onLiveSync(fn) { ui.refresh = () => fn({ kind: 'todo', projectId: 1 }) },
    notifyError(error) { throw error }
  }
  const api = {
    projectExportUrl: () => '#', todosExportUrl: () => '#', workItemsExportUrl: () => '#',
    async getProject() { return structuredClone(project) },
    async updateTodo(id, { status, version }) {
      ui.updates.push([id, status, version])
      const row = todos.find(item => item.id === id)
      row.status = status
      row.completed_at = status === 'done' ? '2026-03-02T11:00:00+08:00' : null
      row.version += 1
      return structuredClone(row)
    },
    async listWorkItems(filters) {
      ui.filters = filters
      return todos.filter(item => item.status === 'done').map(item => ({ ...item, item_kind: 'todo' }))
    }
  }
  const detail = load('views/projects/ProjectDetailView.vue', {
    ...helpers,
    'vue-router': {
      RouterLink: {}, useRoute: () => route,
      onBeforeRouteLeave(fn) { ui.leave = fn },
      onBeforeRouteUpdate(fn) { ui.change = fn },
      useRouter: () => ({
        async replace({ query }) {
          if (!ui.change({ params: route.params, query }, route)) return { type: 'cancelled' }
          route.query = query
        }
      })
    },
    '@/api/client': { api, ApiError: class extends Error {} },
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useLiveMeetingRefresh': { useLiveMeetingRefresh() {} },
    '@/composables/useJiraStatusRefresh': { useJiraStatusRefresh(fn) { ui.visible = fn } }
  }, browser).default
  const app = renderer.createApp({
    setup() {
      const render = detail.setup({})
      return () => { ui.tree = render({}, []); return null }
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await setImmediate()
  return ui
}

function nodes(root) {
  if (!vue.isVNode(root) || root.type === vue.Comment) return []
  return [root, ...(Array.isArray(root.children) ? root.children.flatMap(nodes) : [])]
}
const text = node => nodes(node).map(n => typeof n.children === 'string' ? n.children : '').join('').replace(/\s/g, '')
const card = (ui, id) => nodes(ui.tree).find(n => n.props?.['data-ms-id'] === id)
const row = (ui, id) => nodes(ui.tree).find(n => n.props?.['data-todo-id'] === id)
const rowIds = root => nodes(root).filter(n => n.props?.['data-todo-id']).map(n => n.props['data-todo-id'])
const action = (root, label) => nodes(root).find(n => n.props?.onClick && text(n) === label)
const checks = root => nodes(root).filter(n => n.type === 'input' && n.props.type === 'checkbox' && !n.props.disabled)

function slider(t, root, label) {
  const pager = nodes(root).find(n => n.type === pagination.default && n.props['slider-label'] === label)
  assert.ok(pager, '应提供' + label)
  let tree
  const app = renderer.createApp({
    ...pagination.default,
    inheritAttrs: false,
    setup(props, context) {
      const render = pagination.default.setup(props, context)
      return () => { tree = render({}, []); return null }
    }
  }, pager.props)
  app.mount({})
  t.after(() => app.unmount())
  return nodes(tree).find(n => n.type === 'input' && n.props.type === 'range')
}

async function filterBy(ui, status) {
  const button = nodes(ui.tree).find(n => n.type === 'button' && text(n).startsWith(status))
  assert.ok(button, '应提供「' + status + '」状态筛选')
  button.props.onClick()
  await vue.nextTick()
}

test('项目页有未提交的事件评审时，取消离开保留原事件并允许同事件筛选', async t => {
  const ui = await mount(t, { groupKind: 'events', query: { tab: 'events', event: '28' }, todos: [] })
  const panel = nodes(ui.tree).find(n => n.props?.['selected-event-id'] === 28)
  assert.ok(panel)
  panel.ref.r.value = { hasUnsavedDraft: () => true }
  const change = (query) => ui.change({ params: ui.route.params, query }, ui.route)
  assert.equal(change({ ...ui.route.query, rem_date_by: 'due' }), true)
  assert.equal(ui.prompts, 0)
  assert.equal(change({ tab: 'events', event: '29' }), false)
  assert.equal(ui.leave(), false)
  const viewDropdown = nodes(ui.tree).find(n => n.props?.title === '切换项目子视图' && typeof n.props?.onSelect === 'function')
  assert.ok(viewDropdown)
  viewDropdown.props.onSelect('analytics')
  await setImmediate()
  assert.equal(ui.prompts, 3)
  assert.equal(ui.route.query.event, '28')
  assert.ok(nodes(ui.tree).some(n => n.props?.['selected-event-id'] === 28))
  ui.allowDiscard = true
  viewDropdown.props.onSelect('analytics')
  await setImmediate()
  assert.equal(ui.route.query.tab, 'analytics')
  assert.equal(nodes(ui.tree).some(n => n.props?.['selected-event-id'] === 28), false)
})

test('混合、全部已完成和空里程碑均默认展开，刷新后仍原位同表展示', async t => {
  const ui = await mount(t)
  function check() {
    for (const id of [1, 2, 3]) assert.ok(nodes(card(ui, id)).some(n => n.props?.class === 'ms-bd'))
    const tables = nodes(card(ui, 1)).filter(n => n.type === 'table')
    assert.equal(tables.length, 1)
    assert.match(tables[0].props.class, /ms-todo-table/)
    assert.deepEqual(rowIds(tables[0]), [4, 3, 2])
    assert.deepEqual(rowIds(card(ui, 2)), [5])
    assert.match(text(row(ui, 2)), /已完成/)
    assert.deepEqual(rowIds(ui.tree), [4, 3, 2, 5])
    assert.deepEqual(Array.from(ui.visible().todos, item => item.id), [4, 3, 2, 5])
  }
  check()
  ui.refresh()
  await setImmediate()
  check()
})

test('普通项目不再显示底部归档区', async t => {
  const ui = await mount(t)
  assert.doesNotMatch(text(ui.tree), /已归档待办|底部已归档区/)
  assert.ok(!nodes(ui.tree).some(n => n.props?.class?.includes('arch-card')))
})

test('全选只选未完成项，完成后清除选中并排到未完成项后，取消完成恢复优先级排序', async t => {
  const ui = await mount(t)
  const selectAll = checks(card(ui, 1))[0]
  selectAll.props.onChange({ target: { checked: true } })
  await vue.nextTick()
  assert.match(text(ui.tree), /已选2条待办/)
  assert.equal(checks(row(ui, 2)).length, 0)
  await action(row(ui, 4), '完成').props.onClick()
  await setImmediate()
  assert.deepEqual(rowIds(card(ui, 1)), [3, 4, 2])
  assert.match(row(ui, 4).props.class, /done-row/)
  assert.equal(checks(row(ui, 4)).length, 0)
  assert.match(text(ui.tree), /已选1条待办/)
  await action(row(ui, 4), '取消完成').props.onClick()
  await setImmediate()
  assert.deepEqual(ui.updates, [[4, 'done', 1], [4, 'open', 2]])
  assert.deepEqual(rowIds(card(ui, 1)), [4, 3, 2])
  assert.doesNotMatch(row(ui, 4).props.class, /done-row/)
  assert.equal(checks(row(ui, 4))[0].props.checked, false)
})

test('同一任务取消后再次完成，定位提示从最近一次完成起保留 12 秒', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const ui = await mount(t)
  for (const label of ['完成', '取消完成', '完成']) {
    await action(row(ui, 4), label).props.onClick()
    await setImmediate()
    t.mock.timers.tick(1000)
  }
  t.mock.timers.tick(9000)
  await vue.nextTick()
  assert.ok(action(ui.tree, '定位'))
  t.mock.timers.tick(2000)
  await vue.nextTick()
  assert.equal(action(ui.tree, '定位'), undefined)
})

test('纯已完成里程碑按完成时间倒序，按权限显示取消完成，不能批量操作', async t => {
  const ui = await mount(t, { todos: [
    { ...todo(2, 2, 'done', 'high'), assignee: 'other' },
    { ...todo(1, 2, 'done'), completed_at: '2026-03-02T11:00:00+08:00' }
  ] })
  assert.deepEqual(rowIds(card(ui, 2)), [1, 2])
  assert.equal(checks(card(ui, 2)).length, 0)
  assert.ok(action(row(ui, 1), '取消完成'))
  assert.equal(action(row(ui, 2), '取消完成'), undefined)
})

test('切换全部、未完成、已完成，任务仍归属原里程碑', async t => {
  const ui = await mount(t)
  await filterBy(ui, '未完成')
  assert.deepEqual(rowIds(ui.tree), [4, 3])
  await filterBy(ui, '已完成')
  assert.deepEqual(rowIds(card(ui, 1)), [2])
  assert.deepEqual(rowIds(card(ui, 2)), [5])
  assert.equal(checks(ui.tree).length, 0)
  await filterBy(ui, '全部')
  assert.deepEqual(rowIds(ui.tree), [4, 3, 2, 5])
})

test('分页滑条切换同一里程碑的页码，筛选后回到有效页', async t => {
  const todos = Array.from({ length: 12 }, (_, i) => todo(i + 1, 1, i < 11 ? 'open' : 'done'))
  const ui = await mount(t, { todos: [...todos, todo(15, 2)] })
  const bar = slider(t, card(ui, 1), '里程碑1待办页码')
  assert.ok(bar, '应提供里程碑待办分页滑条')
  assert.equal(Number(bar.props.min), 1)
  assert.equal(Number(bar.props.max), 2)
  assert.deepEqual(rowIds(card(ui, 1)), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
  bar.props.onInput({ target: { value: '2', valueAsNumber: 2 } })
  await vue.nextTick()
  assert.deepEqual(rowIds(card(ui, 1)), [11, 12])
  assert.deepEqual(rowIds(card(ui, 2)), [15])
  await filterBy(ui, '已完成')
  assert.deepEqual(rowIds(ui.tree), [12])
})

test('外层里程碑滑条可进入第二页，只含已完成任务的里程碑也默认展开', async t => {
  const ui = await mount(t, { milestoneCount: 9, todos: [todo(1, 1), todo(2, 9, 'done')] })
  assert.deepEqual(rowIds(ui.tree), [1])
  const bar = slider(t, ui.tree, '里程碑页码')
  assert.equal(Number(bar.props.max), 2)
  bar.props.onInput({ target: { value: '2', valueAsNumber: 2 } })
  await vue.nextTick()
  assert.deepEqual(rowIds(card(ui, 9)), [2])
  assert.deepEqual(Array.from(ui.visible().todos, item => item.id), [2])
})

test('搜索 Jira 单号可找到已完成任务，切换筛选不会保留隐藏任务的勾选', async t => {
  const todos = [todo(1, 1), { ...todo(2, 2, 'done'), jira_key: 'TEST-123' }]
  const ui = await mount(t, { todos })
  checks(row(ui, 1))[0].props.onChange({ target: { checked: true } })
  await vue.nextTick()
  assert.match(text(ui.tree), /已选1条待办/)
  const search = nodes(ui.tree).find(n => n.type === 'input' && n.props.type === 'search')
  search.props['onUpdate:modelValue']('test-123')
  await vue.nextTick()
  assert.deepEqual(rowIds(ui.tree), [2])
  search.props['onUpdate:modelValue']('')
  await vue.nextTick()
  assert.deepEqual(rowIds(ui.tree), [1, 2])
  assert.equal(checks(row(ui, 1))[0].props.checked, false)
})

test('已完成待办的深链接打开原里程碑对应分页，定位目标行', async t => {
  const todos = Array.from({ length: 12 }, (_, i) => todo(i + 1, 2, i === 10 ? 'done' : 'open'))
  const ui = await mount(t, { query: { todo_id: '11' }, todos })
  assert.deepEqual(rowIds(card(ui, 2)), [12, 11])
  assert.match(row(ui, 11).props.class, /focused-todo/)
})

test('会议完成和撤销时，项目页跟随当前可见的深链接目标，手动翻页后不抢回焦点', async t => {
  const todos = Array.from({ length: 22 }, (_, i) => todo(i + 1, 9))
  const ui = await mount(t, { query: { todo_id: '1' }, milestoneCount: 9, todos })
  const update = async status => {
    Object.assign(todos[0], todo(1, 9, status))
    ui.refresh()
    await setImmediate()
  }
  assert.ok(row(ui, 1))
  await update('done')
  assert.deepEqual(rowIds(card(ui, 9)), [22, 1])
  assert.match(row(ui, 1).props.class, /focused-todo/)
  await update('open')
  assert.equal(rowIds(card(ui, 9))[0], 1)
  slider(t, card(ui, 9), '里程碑9待办页码').props.onInput({ target: { value: '2', valueAsNumber: 2 } })
  await vue.nextTick()
  await update('done')
  assert.equal(rowIds(card(ui, 9))[0], 12)
  assert.equal(row(ui, 1), undefined)
})

test('主动定位后即使完成提示已消失，会议撤销仍跟随该任务，筛选条件优先', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const todos = Array.from({ length: 12 }, (_, i) => todo(i + 1, 1))
  const ui = await mount(t, { todos })
  await action(row(ui, 1), '完成').props.onClick()
  await setImmediate()
  assert.equal(row(ui, 1), undefined)
  await action(ui.tree, '定位').props.onClick()
  assert.deepEqual(rowIds(card(ui, 1)), [12, 1])
  t.mock.timers.tick(13000)
  await vue.nextTick()
  assert.equal(action(ui.tree, '定位'), undefined)
  Object.assign(todos[0], todo(1, 1))
  ui.refresh()
  await setImmediate()
  assert.equal(rowIds(card(ui, 1))[0], 1)
  await filterBy(ui, '未完成')
  Object.assign(todos[0], todo(1, 1, 'done'))
  ui.refresh()
  await setImmediate()
  assert.equal(row(ui, 1), undefined)
  assert.equal(rowIds(card(ui, 1))[0], 2)
})

test('其他人完成相邻待办导致目标跨过第 10 条边界时，已定位的任务仍可见', async t => {
  const todos = Array.from({ length: 12 }, (_, i) => todo(i + 1, 1))
  const ui = await mount(t, { query: { todo_id: '11' }, todos })
  assert.deepEqual(rowIds(card(ui, 1)), [11, 12])
  Object.assign(todos[0], todo(1, 1, 'done'))
  ui.refresh()
  await setImmediate()
  assert.equal(rowIds(card(ui, 1)).at(-1), 11)
  Object.assign(todos[0], todo(1, 1))
  ui.refresh()
  await setImmediate()
  assert.deepEqual(rowIds(card(ui, 1)), [11, 12])
})

test('按完成日期筛选保留任务原里程碑，清除筛选后恢复未完成项', async t => {
  const ui = await mount(t, { query: { date_by: 'completed', date_preset: 'custom',
    date_from: '2026-03-01', date_to: '2026-03-01' } })
  assert.equal(ui.filters.date_by, 'completed')
  assert.deepEqual(rowIds(card(ui, 1)), [2])
  assert.deepEqual(rowIds(card(ui, 2)), [5])
  assert.doesNotMatch(text(ui.tree), /归档待办/)
  action(ui.tree, '查看全部待办').props.onClick()
  await setImmediate()
  assert.deepEqual(rowIds(card(ui, 1)), [4, 3, 2])
})
