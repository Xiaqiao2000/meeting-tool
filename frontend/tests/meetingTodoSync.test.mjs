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
    '@/utils/format': format, '@/utils/jiraActions': jira, '@/composables/useClientPagination': pagination,
    '@/router/navigation': { restoredPageSize: (_, options) => options[0], parsePositiveIntQuery: () => null },
    '@/composables/useLiveMeetingRefresh': { useLiveMeetingRefresh: (_, update) => { liveUpdate = update } },
    '@/stores/app': { useAppStore: () => store }, '@/api/client': { api },
    '@/stores/jiraCompletion': { confirmLinkedCompletion: async () => true }
  }
  const exports = {}
  runInNewContext(code, { exports, require: id => modules[id] ?? {}, setTimeout, clearTimeout })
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
  return { vm, props, api, liveUpdate, refresh, writes, row: () => props.meeting.projects[0].todos[0] }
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
