import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import ts from 'typescript'
import * as pagination from '../src/composables/useClientPagination.ts'
import * as format from '../src/utils/format.ts'
import * as jira from '../src/utils/jiraActions.ts'
import * as workItemStatus from '../src/utils/workItemStatus.ts'

// 运行两个真实视图的 setup 和响应式更新，隔离页面导航、计时器和外部请求。
function compile(file) {
  const source = readFileSync(new URL('../src/views/' + file + '.vue', import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id: 'meeting-sync' })
  return ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
}
const screen = compile('screen/OpsScreenView')
const reporter = compile('meetings/MeetingReporterTab')
const leader = compile('meetings/MeetingLeaderTab')

function snapshot(status = 'open', version = 1) {
  const row = { id: 1, project_id: 4, title: '标题' + version, status, version, assignee: 'demo' }
  const todos = [row, { ...row, id: 2, status: 'doing' }, { ...row, id: 3, status: 'done' }]
  return { id: 8, status: 'live', version: 3, projects: [{ id: 4, name: '测试项目', todos, report: {} }] }
}

async function setup(t, code) {
  const props = vue.reactive({ meeting: snapshot(), currentProjectId: 4 })
  const writes = []
  let liveUpdate
  const store = {
    state: { user: { id: 'demo' }, groups: [], people: [] },
    canEditTodoInProject: () => true, canEditMeetingReport: () => true, canCreateTodoJira: () => true,
    toast() {}, emitLiveSync() {}, notifyError(err) { throw err }
  }
  const api = {
    listMilestones: async () => [], listMeetings: async () => [props.meeting],
    getMeeting: async () => props.meeting,
    updateTodo: async (id, patch) => { writes.push({ id, ...patch }) }
  }
  const modules = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({}), onBeforeRouteLeave() {}, onBeforeRouteUpdate() {} },
    '@/utils/format': format, '@/utils/jiraActions': jira, '@/utils/workItemStatus': workItemStatus,
    '@/composables/useClientPagination': pagination,
    '@/router/navigation': { restoredPageSize: (_, options) => options[0], parsePositiveIntQuery: () => null },
    '@/composables/useLiveMeetingRefresh': { useLiveMeetingRefresh: (_, update) => { liveUpdate = update } },
    '@/stores/app': { useAppStore: () => store }, '@/api/client': { api },
    '@/stores/jiraCompletion': { confirmLinkedCompletion: async () => true }
  }
  const exports = {}
  const window = { confirm() { throw new Error('unexpected discard prompt') } }
  runInNewContext(code, { exports, require: id => modules[id] ?? {}, setTimeout, clearTimeout, window })
  const scope = vue.effectScope()
  t.after(() => scope.stop())
  const vm = scope.run(() => exports.default.setup(props, { expose() {}, emit() {} }))
  const refresh = async next => {
    props.meeting = next
    if (code === screen) vm.selectedMeeting.value = props.meeting
    await vue.nextTick()
  }
  if (code === screen) {
    vm.scopeType.value = 'meeting'
    vm.selectedMeetingId.value = props.meeting.id
    vm.showCompletedInReport.value = true
    await refresh(props.meeting)
  }
  return { vm, props, api, liveUpdate, refresh, writes, window, row: () => props.meeting.projects[0].todos[0] }
}

for (const [name, code] of [['汇报', reporter], ['大屏', screen]]) {
  test(name + '全选跳过完成项，更新后仅清理已完成的勾选，重开不自动勾回', async t => {
    const { vm, refresh, row } = await setup(t, code)
    if (code === screen) vm.toggleSelectAllReportPage()
    else vm.toggleSelectAllTodos(true)
    const ids = () => Array.from(vm.selectedJiraTodos.value, t => t.id)
    assert.deepEqual(ids(), [1, 2])
    await refresh(snapshot('done', 2))
    assert.deepEqual(ids(), [2])
    assert.equal(vm.canSelectJira(row()), false)
    assert.equal(vm.canInlineCreateJira(row()), true)
    await refresh(snapshot('open', 3))
    assert.deepEqual(ids(), [2])
    await refresh({ ...snapshot(), status: 'ended' })
    assert.deepEqual(ids(), [])
    assert.equal(vm.canInlineCreateJira(row()), false)
  })
}

test('大屏标题编辑遇到远端修改，失焦不覆盖，核对后可显式提交', async t => {
  const { vm, refresh, writes, row } = await setup(t, screen)
  await vm.startEditTitle(row())
  vm.editingTitleValue.value = '保留我的输入'
  await refresh(snapshot('open', 2))
  await vm.commitEditTitle(row())
  assert.deepEqual(writes, [])
  assert.equal(vm.editingTitleValue.value, '保留我的输入')
  await vm.commitEditTitle(row(), true)
  assert.deepEqual(writes, [{ id: 1, version: 2, title: '保留我的输入', meeting_id: 8 }])
  assert.equal(vm.editingTitleTodo.value, null)
})

for (const [name, code] of [['项目汇报', reporter], ['整体概览', leader]]) {
  test(name + '通过 AI 填入的会议结论与手工编辑一样，不能被轮询覆盖', async t => {
    const { vm, refresh } = await setup(t, code)
    vm.onApplyConclusionSummary({ brief: '演练确认事项' }, () => {})
    const draft = () => code === reporter ? vm.reportForm : vm.activeReportDraft.value
    assert.equal(draft().conclusion, '演练确认事项')
    await refresh({ ...snapshot(), version: 4 })
    assert.equal(draft().conclusion, '演练确认事项')
    assert.equal(code === reporter ? vm.isConclusionDraftDirty.value : vm.dirtyMap[4], true)
  })
}

test('前一个项目提交的响应不能清空当前项目的汇报草稿', async t => {
  const { vm, api, props } = await setup(t, reporter)
  const original = snapshot()
  props.meeting.projects.push({ ...original.projects[0], id: 5, name: '第二个项目' })
  let resolve
  api.submitReport = () => new Promise(ok => { resolve = ok })
  const saving = vm.saveReport(true)
  props.currentProjectId = 5
  await vue.nextTick()
  vm.reportForm.progress = '第二个项目草稿'
  vm.reportDirty.value = true
  resolve(original)
  await saving
  assert.equal(vm.reportBaseProjectId.value, 5)
  assert.equal(vm.reportForm.progress, '第二个项目草稿')
  assert.equal(vm.reportDirty.value, true)
})

test('大屏只跟随主持人切换过的项目，正在编辑时推迟切换', async t => {
  const { vm, props, liveUpdate } = await setup(t, screen)
  props.meeting.current_project_id = 4
  const next = { ...snapshot(), version: 4, current_project_id: 5 }
  next.projects.push({ ...next.projects[0], id: 5, name: '第二个项目' })
  liveUpdate(next)
  await vue.nextTick()
  assert.equal(vm.currentProjectId.value, 5)
  vm.currentProjectId.value = 4
  await vue.nextTick()
  liveUpdate({ ...next, version: 5 })
  assert.equal(vm.currentProjectId.value, 4)
  vm.currentProjectId.value = 5
  await vue.nextTick()
  vm.reportModalOpen.value = true
  liveUpdate({ ...next, version: 6, current_project_id: 4 })
  await vue.nextTick()
  assert.equal(vm.currentProjectId.value, 5)
  vm.reportModalOpen.value = false
  await vue.nextTick()
  assert.equal(vm.currentProjectId.value, 4)
})

test('大屏实时刷新不收起更多信息，跟随或切换项目时自动关闭项目待办分析与更多信息', async t => {
  const { vm, props, liveUpdate } = await setup(t, screen)
  props.meeting.current_project_id = 4
  props.meeting.projects = [
    {
      id: 4,
      name: '事件项目甲',
      group_kind: 'events',
      todos: [],
      report: {},
      meeting_events: [{ id: 101, title: '故障1', tasks: [] }]
    },
    {
      id: 5,
      name: '事件项目乙',
      group_kind: 'events',
      todos: [],
      report: {},
      meeting_events: [{ id: 201, title: '故障2', tasks: [] }]
    }
  ]
  vm.selectedMeeting.value = { ...props.meeting }
  await vue.nextTick()

  vm.screenHeaderExtrasOpen.value = true
  vm.reportAnalyticsOpen.value = true
  // 同项目轮询产生新数组引用：不能折叠更多信息
  liveUpdate({
    ...props.meeting,
    version: 4,
    projects: props.meeting.projects.map(p => ({ ...p, meeting_events: [...p.meeting_events] }))
  })
  await vue.nextTick()
  assert.equal(vm.screenHeaderExtrasOpen.value, true)
  assert.equal(vm.reportAnalyticsOpen.value, true)

  // 主持人投屏切换到项目 5：跟随切换并自动关闭待办分析与更多信息
  liveUpdate({
    ...props.meeting,
    version: 5,
    current_project_id: 5
  })
  await vue.nextTick()
  assert.equal(vm.currentProjectId.value, 5)
  assert.equal(vm.reportAnalyticsOpen.value, false)
  assert.equal(vm.screenHeaderExtrasOpen.value, false)
})

test('已结束会议事件项目锁定摘要快照模式；跨项目跳事件与非本场事件不串待办', async t => {
  const { vm, props, refresh } = await setup(t, reporter)
  const evProjA = {
    id: 4,
    name: '事件甲',
    group_kind: 'events',
    todos: [],
    report: {},
    meeting_events: [
      { id: 11, title: '事件11', tasks: [{ id: 1, plan: 'short', title: '甲待办', done: false }] }
    ]
  }
  const evProjB = {
    id: 5,
    name: '事件乙',
    group_kind: 'events',
    todos: [],
    report: {},
    meeting_events: [
      { id: 21, title: '事件21', tasks: [] },
      { id: 22, title: '事件22', tasks: [{ id: 2, plan: 'long', title: '乙22待办', done: false }] }
    ]
  }
  await refresh({ id: 8, status: 'live', version: 3, projects: [evProjA, evProjB] })
  // 非本场事件 E99 加载中时，不回退错显当前项目首事件待办
  vm.activeMeetingEventId.value = 99
  await vue.nextTick()
  assert.equal(vm.activeEventSelfReviewTasks.value.length, 0)

  // 跨项目跳到项目 5 的第 2 起事件 22，切项目后不应被 watch 覆写回事件 21
  vm.jumpInMeetingToProject(5, 22)
  props.currentProjectId = 5
  await vue.nextTick()
  assert.equal(vm.activeMeetingEventId.value, 22)

  // 会议结束后自动切回只读摘要模式，关闭实时项目分析，且忽略实时事件详情
  vm.inlineAnalyticsOpen.value = true
  vm.activeEmbeddedEventDetail.value = { event: { id: 22 }, tasks: [{ id: 99, plan: 'short', title: '实时篡改', done: true }] }
  await refresh({ id: 8, status: 'ended', version: 4, projects: [evProjA, evProjB] })
  assert.equal(vm.eventWorkspaceMode.value, 'summary')
  assert.equal(vm.inlineAnalyticsOpen.value, false)
  assert.equal(vm.activeEventSelfReviewTasks.value[0]?.title, '乙22待办')
  vm.openEmbeddedEvent(22)
  assert.equal(vm.eventWorkspaceMode.value, 'summary')
})

test('大屏统一待办状态判定：复用北京时间口径，日期已过且 overdue=false 仍算逾期，已完成优先', async (t) => {
  const { vm } = await setup(t, screen)
  const today = workItemStatus.beijingTodayIso()
  const yesterday = workItemStatus.addDaysIso(today, -1)
  const inTwoDays = workItemStatus.addDaysIso(today, 2)

  assert.equal(
    vm.isWorkItemOverdue({ status: 'open', overdue: false, end_date: yesterday }),
    true
  )
  assert.equal(
    vm.isWorkItemOverdue({ status: 'done', overdue: true, end_date: yesterday }),
    false
  )
  assert.equal(
    vm.isWorkItemDueSoon({ status: 'open', overdue: false, end_date: inTwoDays }),
    true
  )
})

const eventSwitch = compile('meetings/MeetingEventSwitch')

function eventRows(count) {
  return Array.from({ length: count }, (_, i) => ({
    id: i + 1, title: '事件' + (i + 1), total: 2, done: i % 2, overdue: i === 0 ? 2 : 0
  }))
}

test('事件切换区常显 4 起，展开后收起保留第 8 起，逾期按事件计数，切换范围后恢复紧凑视图', async t => {
  const props = vue.reactive({ events: eventRows(4), inProject: false, selected: 4 })
  const exports = {}
  runInNewContext(eventSwitch, { exports, require: () => vue })
  const scope = vue.effectScope()
  t.after(() => scope.stop())
  const vm = scope.run(() => exports.default.setup(props, { expose() {}, emit() {} }))
  const visible = () => Array.from(vm.displayed.value, row => row.id)
  assert.deepEqual(visible(), [1, 2, 3, 4])
  assert.equal(vm.overdue.value, 1)
  props.events = eventRows(8)
  await vm.toggleList()
  assert.deepEqual(visible(), [1, 2, 3, 4, 5, 6, 7, 8])
  props.selected = 8
  await vm.toggleList()
  assert.deepEqual(visible(), [1, 2, 3, 8])
  assert.deepEqual(props.events.map(row => row.id), [1, 2, 3, 4, 5, 6, 7, 8])
  await vm.toggleList()
  props.inProject = true
  await vue.nextTick()
  assert.equal(vm.expanded.value, false)
  assert.deepEqual(visible(), [1, 2, 3, 8])
  props.events = []
  assert.deepEqual(visible(), [])
})

test('超过 4 起可直接滚动，选中不重排，展开和收起定位当前事件，刷新相同列表不抢滚动位置', async t => {
  const props = vue.reactive({ events: eventRows(17), inProject: false, selected: 1 })
  const exports = {}
  runInNewContext(eventSwitch, { exports, require: () => vue })
  const scope = vue.effectScope()
  t.after(() => scope.stop())
  const vm = scope.run(() => exports.default.setup(props, { expose() {}, emit() {} }))
  const ids = () => Array.from(vm.listEntries.value, row => row.id)
  const original = props.events.map(row => row.id)
  assert.deepEqual(ids(), original)
  assert.equal(vm.expanded.value, false)
  const viewport = {
    clientHeight: 90, scrollTop: 0,
    querySelector: () => {
      const index = ids().indexOf(props.selected)
      return index < 0 ? null : { offsetTop: 2 + 46 * Math.floor(index / 2), offsetHeight: 40 }
    }
  }
  vm.list.value = vue.markRaw(viewport)
  const selectedVisible = () => {
    const row = viewport.querySelector()
    return row.offsetTop >= viewport.scrollTop &&
      row.offsetTop + row.offsetHeight <= viewport.scrollTop + viewport.clientHeight
  }
  viewport.scrollTop = 92
  props.selected = 7
  await vue.nextTick()
  assert.equal(viewport.scrollTop, 92)
  assert.deepEqual(ids(), original)
  props.selected = 17
  await vue.nextTick()
  assert.ok(selectedVisible())
  viewport.clientHeight = 182
  await vm.toggleList()
  assert.ok(selectedVisible())
  viewport.clientHeight = 90
  await vm.toggleList()
  assert.ok(selectedVisible())
  assert.deepEqual(ids().slice(0, 4), [1, 2, 3, 17])
  assert.deepEqual(ids().sort((a, b) => a - b), original)
  viewport.scrollTop = 138
  props.events = eventRows(17)
  await vue.nextTick()
  assert.equal(viewport.scrollTop, 138)
  props.events = eventRows(4)
  props.selected = 2
  await vue.nextTick()
  assert.equal(viewport.scrollTop, 0)
  assert.deepEqual(ids(), [1, 2, 3, 4])
})

async function withEvents(t, count = 4) {
  const app = await setup(t, reporter)
  const meeting = snapshot()
  Object.assign(meeting.projects[0], { group_kind: 'events', meeting_events: eventRows(count) })
  await app.refresh(meeting)
  return app
}

test('切换范围与摘要不丢草稿，拒绝放弃时留在原事件，确认后重置报告标签', async t => {
  const { vm, api, window } = await withEvents(t)
  let prompts = 0
  window.confirm = () => { prompts++; return false }
  let requested = 0
  api.listProjectRemediations = async () => { requested++; return eventRows(8) }
  assert.equal(vm.activeMeetingEventId.value, 1)
  assert.equal(vm.meetingProgress.value.done, 2)
  assert.equal(vm.meetingProgress.value.total, 8)
  vm.selectMeetingEvent(3)
  await vue.nextTick()
  vm.embeddedPanelRef.value = { hasUnsavedDraft: () => true }
  vm.selectMeetingEvent(4)
  assert.equal(vm.activeMeetingEventId.value, 3)
  assert.equal(requested, 0)
  await vm.toggleShowAllProjectEvents()
  assert.equal(vm.activeMeetingEventId.value, 3)
  assert.equal(vm.showAllProjectEvents.value, true)
  assert.equal(requested, 1)
  assert.equal(vm.meetingProgress.value.total, 8)
  vm.summaryOpen.value = true
  vm.openEmbeddedEvent(1)
  assert.equal(vm.summaryOpen.value, true)
  assert.equal(vm.activeMeetingEventId.value, 3)
  assert.equal(prompts, 2)
  window.confirm = () => true
  vm.selectMeetingEvent(8)
  await vue.nextTick()
  vm.embeddedWorkspaceTab.value = 'tasks'
  window.confirm = () => false
  await vm.toggleShowAllProjectEvents()
  assert.equal(vm.showAllProjectEvents.value, true)
  assert.equal(vm.activeMeetingEventId.value, 8)
  window.confirm = () => true
  vm.openEmbeddedEvent(2)
  await vue.nextTick()
  assert.equal(vm.activeMeetingEventId.value, 2)
  assert.equal(vm.showAllProjectEvents.value, false)
  assert.equal(vm.summaryOpen.value, false)
  assert.equal(vm.embeddedWorkspaceTab.value, 'report')
})

test('本场无事件可查看项目全部事件，返回后清空详情，旧请求不能覆盖结会快照', async t => {
  const { vm, api, props, refresh } = await withEvents(t, 0)
  assert.equal(vm.activeMeetingEventId.value, null)
  api.listProjectRemediations = async () => eventRows(2)
  await vm.toggleShowAllProjectEvents()
  assert.equal(vm.activeMeetingEventId.value, 1)
  await vm.toggleShowAllProjectEvents()
  assert.equal(vm.activeMeetingEventId.value, null)
  const pending = Promise.withResolvers()
  api.listProjectRemediations = () => pending.promise
  const loading = vm.toggleShowAllProjectEvents()
  await refresh({ ...props.meeting, status: 'ended' })
  pending.resolve(eventRows(8))
  await loading
  assert.equal(vm.showAllProjectEvents.value, false)
  assert.equal(vm.activeMeetingEventId.value, null)
  assert.equal(vm.eventWorkspaceMode.value, 'summary')
})

test('项目全部事件缺少当前事件时先检查未保存草稿，取消切换后不卸载原报告', async t => {
  const { vm, api, window } = await withEvents(t)
  vm.selectMeetingEvent(4)
  await vue.nextTick()
  vm.embeddedPanelRef.value = { hasUnsavedDraft: () => true }
  window.confirm = () => false
  api.listProjectRemediations = async () => eventRows(2)
  await vm.toggleShowAllProjectEvents()
  assert.equal(vm.showAllProjectEvents.value, false)
  assert.equal(vm.activeMeetingEventId.value, 4)
  assert.equal(vm.loadingAllProjectEvents.value, false)
})
