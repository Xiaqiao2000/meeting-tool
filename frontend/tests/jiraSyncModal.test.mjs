import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'
import * as format from '../src/utils/format.ts'
import * as actions from '../src/utils/jiraActions.ts'
import * as pagination from '../src/composables/useClientPagination.ts'

// 真实弹窗 setup 和 Vue 响应式生命周期，接口和子组件全部在内存中替代。
const source = readFileSync(new URL('../src/components/JiraSyncModal.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'jira-sync' })
const { outputText } = ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

function mountModal(t) {
  const props = vue.reactive({ open: false, todos: [], remediation: undefined })
  const requests = []
  const store = {
    state: { people: ['demo'] }, personOf: () => ({ active: true, role: 'member' }),
    filterSelectableMemberIds: ids => ids, toast() {}, notifyError(err) { throw err }
  }
  const api = {
    listJiraSystems: async () => ({ configured: true, systems: [] }),
    listProjects: async () => [1, 2].map(id => ({ id, reporter: 'demo' })),
    getJiraCreateOptions: async () => ({ categories: ['演示'], create_url_configured: true }),
    listTodos: async () => props.todos,
    getEventRemediation: async () => ({ tasks: props.todos }),
    submitJira: async (ids, options, meetingId, openOnly) => { requests.push({ ids, options, openOnly }); return [] },
    submitRemediationJira: async (project, event, id, version, retry, options) => {
      requests.push({ project, event, id, options })
      return { todo_id: id, state: 'linked' }
    }
  }
  const modules = {
    vue, '@/api/client': { api }, '@/stores/app': { useAppStore: () => store },
    '@/utils/format': format, '@/utils/jiraActions': actions, '@/composables/useClientPagination': pagination
  }
  const exports = {}
  runInNewContext(outputText, { exports, require: id => id.endsWith('.vue') ? {} : modules[id] })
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
  const open = async (todos, remediation) => {
    Object.assign(props, { open: true, todos, remediation })
    await new Promise(resolve => setImmediate(resolve))
  }
  const close = async () => { props.open = false; await vue.nextTick() }
  return { vm, requests, open, close, props }
}

const row = (id, project_id, jira_gateway = false) => ({
  id, project_id, jira_gateway, title: '演示', description: '原文' + project_id, assignee: 'demo',
  sync_state: 'unlinked', jira_key: null, start_date: '2026-01-01', end_date: '2026-01-02'
})
const remediation = { projectId: 2, eventId: 3, taskId: 1, version: 1, canRetry: true }
const doc = { sections: [{ label: '测试', text: '初始批次内容' }] }

test('勾选转 Jira 时保留弹窗草稿，已失效的选择不能提交，单条操作独立', async t => {
  const { vm, requests, open, close, props } = mountModal(t)
  props.openOnly = true
  await open([row(1, 1), row(2, 1)])
  vm.focusedDescription.value = '编辑中的草稿'
  props.todos = [row(2, 1)]
  await vue.nextTick()
  assert.match(vm.confirmDisabledReason.value, /重新勾选/)
  await vm.runSubmit()
  assert.equal(requests.length, 0)
  assert.equal(vm.focusedDescription.value, '编辑中的草稿')
  await close()
  await open([row(2, 1)])
  await vm.runSubmit()
  assert.equal(requests[0].openOnly, true)
  await close()
  props.openOnly = false
  await open([{ ...row(1, 1), status: 'done' }])
  await vm.runSubmit()
  assert.equal(requests[1].openOnly, false)
})

test('关闭清除手工草稿，重新打开同号整改不会提交上一批描述', async t => {
  const { vm, requests, open, close } = mountModal(t)
  await open([row(1, 1)])
  vm.focusedDescription.value = '普通待办专用内容'
  await close()
  await open([row(1, 2)], remediation)
  await vm.runSubmit()
  assert.equal(requests[0].options, undefined)
  assert.equal(vm.focusedDescription.value, '原文2')
})

test('同批逐行保留，普通与整改同 ID 跨项目重开不串描述，旧生成回调不能写入', async t => {
  const { vm, requests, open, close } = mountModal(t)
  await open([row(1, 1), row(2, 1)])
  const apply = vue.unref(vm.onApplyJiraDescription)
  apply(doc, () => {})
  assert.match(vm.focusedDescription.value, /初始批次内容/)
  vm.focusedTodoId.value = 2
  vm.focusedDescription.value = '第二行'
  apply(doc, () => assert.fail('旧行回调不能填入新行'))
  assert.equal(vm.focusedDescription.value, '第二行')
  vm.focusedTodoId.value = 1
  assert.match(vm.focusedDescription.value, /初始批次内容/)
  await close()
  await open([row(1, 2)], remediation)
  assert.equal(vm.focusedDescription.value, '原文2')
  assert.equal(vm.descBoxOpen.value, false)
  apply(doc, () => assert.fail('旧批次回调不能填入新批次'))
  await vm.runSubmit()
  assert.equal(requests[0].project, 2)
  assert.equal(requests[0].options, undefined)
})

for (const gateway of [false, true]) {
  test((gateway ? '网关' : '传统') + '提交时空白沿用原文，显式内容单独发送', async t => {
    const { vm, requests, open } = mountModal(t)
    await open([row(1, 1, gateway), row(2, 1, gateway)])
    if (gateway) for (const draft of Object.values(vm.draft.value)) draft.category = '演示'
    vm.focusedDescription.value = '   '
    assert.equal(vm.focusedDescriptionModified.value, false)
    vm.focusedTodoId.value = 2
    vm.focusedDescription.value = ' 补充说明 '
    await vm.runSubmit()
    assert.equal(requests[0].options[1]?.description, undefined)
    assert.equal(requests[0].options[2].description, '补充说明')
  })
}
