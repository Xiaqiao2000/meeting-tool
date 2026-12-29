import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import ts from 'typescript'
import * as jira from '../src/utils/jiraActions.ts'

const source = readFileSync(new URL('../src/components/JiraVerificationAction.vue', import.meta.url), 'utf8')
const compiled = compileScript(parse(source).descriptor, { id: 'jira-verification' })
const script = ts.transpileModule(compiled.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
}).outputText
class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status }
}

function setup(t) {
  const todo = { id: 7, project_id: 4, milestone_id: 2, version: 8, sync_state: 'uncertain', jira_gateway: true }
  const props = vue.reactive({ todo, project: { id: 4, group_kind: 'standard' }, busy: false })
  const events = [], calls = [], messages = []
  const store = {
    state: vue.reactive({ user: { id: 'lead' } }), isManager: vue.ref(true),
    isArchivedProject: p => p.status === 'paused', canManageTodoJira: (_, p) => !p.outside,
    toast: msg => messages.push(msg), notifyError: e => messages.push(e.message)
  }
  const api = {
    getJiraVerification: async id => {
      calls.push(['get', id])
      return { version: 8, token: 'original', system_id: 'YWFW', request_id: 'create-7', reported_key: '' }
    },
    lookupJiraVerification: async (id, token, key) => {
      calls.push(['lookup', id, token, key])
      return { token: 'checked', jira_key: key, request_matched: false, jira_status: '处理中' }
    },
    resolveJiraVerification: async (id, decision) => {
      calls.push(['post', id, { ...decision }])
      return { state: decision.action === 'link' ? 'synced' : 'queued', jira_key: decision.jira_key ?? null }
    }
  }
  let dispose
  const modules = {
    vue: { ...vue, useId: () => 'field', onBeforeUnmount(fn) { dispose = fn } },
    '@/api/client': { api, ApiError }, '@/stores/app': { useAppStore: () => store }, '@/utils/jiraActions': jira
  }
  const exports = {}
  runInNewContext(script, { exports, AbortController, require: id => modules[id] ?? {} })
  const scope = vue.effectScope()
  const vm = scope.run(() => exports.default.setup(props, { expose() {}, emit: (...args) => events.push(args) }))
  t.after(() => { dispose(); scope.stop() })
  return { props, vm, store, api, calls, events, messages, dispose }
}

test('仅参与项目的管理人员能核实普通待办，批量重试排除网关待确认任务', async t => {
  const { props, vm, store, calls } = setup(t)
  assert.equal(vm.allowed.value, true)
  assert.equal(jira.isTodoJiraRetryable(props.todo), false)
  for (const patch of [
    { milestone_id: null }, { item_kind: 'remediation' }, { jira_gateway: false }, { jira_key: 'YWFW-1' },
    { sync_state: 'failed' }, { sync_state: 'running' }, { sync_state: 'queued' }, { sync_state: 'synced' }
  ]) assert.equal(jira.needsVerification({ ...props.todo, ...patch }), false)
  const original = props.project
  for (const p of [{ id: 9 }, { id: 4, outside: true }, { id: 4, status: 'paused' }, { id: 4, group_kind: 'events' }]) {
    props.project = p
    assert.equal(vm.allowed.value, false)
    await vm.open()
  }
  props.project = original
  store.isManager.value = false
  await vm.open()
  assert.equal(calls.length, 0)
  assert.equal(jira.isTodoJiraRetryable({ ...props.todo, jira_gateway: false }), true)
  assert.equal(jira.isTodoJiraRetryable({ ...props.todo, sync_state: 'failed' }), true)
})

test('核实未建单需要勾选和二次确认，双击只提交一次，不把排队显示为已关联', async t => {
  const { vm, calls, events, messages } = setup(t)
  await Promise.all([vm.open(), vm.open()])
  vm.choose('retry')
  assert.equal(vm.ready.value, false)
  vm.checked.value = true
  assert.equal(vm.ready.value, true)
  await vm.finish()
  assert.deepEqual(calls, [['get', 7]])
  vm.confirming.value = true
  await Promise.all([vm.finish(), vm.finish()])
  assert.deepEqual(calls[1], ['post', 7, { action: 'resubmit', token: 'original', confirmed: true }])
  assert.equal(calls.length, 2)
  assert.deepEqual(events, [['resolved', { state: 'queued', jira_key: null }]])
  assert.match(messages[0], /等待 Jira/)
  assert.equal(vm.selected.value, null)
})

test('关联必须核单，缺原始编号需人工确认，修改键或切换处理路径后旧结果失效', async t => {
  const { vm, calls, events } = setup(t)
  await vm.open()
  vm.choose('link')
  vm.entered.value = 'OTHER-1'
  await vm.checkKey()
  assert.equal(calls.length, 1)
  vm.entered.value = ' ywfw-13 '
  await vm.checkKey()
  assert.deepEqual(calls[1], ['lookup', 7, 'original', 'YWFW-13'])
  assert.equal(vm.ready.value, false)
  vm.checked.value = true
  assert.equal(vm.ready.value, true)
  vm.entered.value = 'YWFW-14'
  assert.equal(vm.ready.value, false)
  assert.equal(vm.issue.value, null)
  assert.equal(vm.checked.value, false)
  await vm.checkKey()
  vm.choose('retry')
  assert.equal(vm.ready.value, false)
  assert.equal(vm.issue.value, null)
  vm.choose('link')
  vm.entered.value = 'YWFW-14'
  await vm.checkKey()
  vm.checked.value = true
  vm.confirming.value = true
  await vm.finish()
  assert.deepEqual(calls.at(-1), ['post', 7, { action: 'link', token: 'checked', jira_key: 'YWFW-14', confirmed: true }])
  assert.deepEqual(events, [['resolved', { state: 'synced', jira_key: 'YWFW-14' }]])
})

test('原请求编号一致或已知返回单号时禁止切换为重提', async t => {
  const { vm, api } = setup(t)
  const lookup = api.lookupJiraVerification
  api.lookupJiraVerification = async (...args) => ({ ...await lookup(...args), request_matched: true })
  await vm.open()
  vm.choose('link')
  vm.entered.value = 'YWFW-13'
  await vm.checkKey()
  assert.equal(vm.ready.value, true)
  vm.choose('retry')
  assert.equal(vm.mode.value, 'link')
  vm.close()
  const get = api.getJiraVerification
  api.getJiraVerification = async id => ({ ...await get(id), reported_key: 'YWFW-13' })
  await vm.open()
  assert.equal(vm.mode.value, 'link')
  assert.equal(vm.entered.value, 'YWFW-13')
  vm.choose('retry')
  assert.equal(vm.mode.value, 'link')
  assert.equal(vm.ready.value, false)
})

test('权限或版本变化关闭核实，晚到的查单结果不能写入已关闭的弹窗', async t => {
  const { vm, api, props, store, calls } = setup(t)
  await vm.open()
  vm.choose('link')
  vm.entered.value = 'YWFW-13'
  const lookup = Promise.withResolvers()
  api.lookupJiraVerification = () => lookup.promise
  const pending = vm.checkKey()
  store.isManager.value = false
  await vue.nextTick()
  lookup.resolve({ jira_key: 'YWFW-13', request_matched: true, token: 'ignored' })
  await pending
  assert.equal(vm.selected.value, null)
  assert.equal(vm.issue.value, null)
  store.isManager.value = true
  await vue.nextTick()
  await vm.open()
  vm.choose('retry')
  vm.checked.value = vm.confirming.value = true
  props.todo.version++
  await vm.finish()
  assert.equal(vm.selected.value, null)
  assert.equal(calls.some(row => row[0] === 'post'), false)
})

test('核单失败原地提示，确认响应丢失只刷新状态不自动重发', async t => {
  const { vm, api, events, messages } = setup(t)
  await vm.open()
  vm.choose('link')
  vm.entered.value = 'YWFW-32'
  api.lookupJiraVerification = async () => { throw new ApiError('已关联', 409) }
  await vm.checkKey()
  assert.equal(vm.error.value, '已关联')
  assert.equal(vm.ready.value, false)
  vm.choose('retry')
  vm.checked.value = vm.confirming.value = true
  let posts = 0
  api.resolveJiraVerification = async () => { posts++; throw new Error('connection interrupted') }
  await vm.finish()
  await vm.finish()
  assert.equal(posts, 1)
  assert.deepEqual(events, [['refresh']])
  assert.equal(vm.selected.value, null)
  assert.match(messages[0], /勿重复提交/)
})

test('工单号已明确但状态不完整时，界面不能转为重提，可继续核实同一工单', async t => {
  const { vm, api } = setup(t)
  await vm.open()
  vm.choose('link')
  vm.entered.value = 'YWFW-13'
  const failure = new ApiError('原请求已建单，但工单状态无效', 409)
  failure.data = { reported_key: 'YWFW-13' }
  api.lookupJiraVerification = async () => { throw failure }
  await vm.checkKey()
  assert.equal(vm.selected.value.reported_key, 'YWFW-13')
  vm.choose('retry')
  assert.equal(vm.mode.value, 'link')
  assert.equal(vm.ready.value, false)
  assert.match(vm.error.value, /工单状态无效/)
  api.lookupJiraVerification = async () => ({ jira_key: 'YWFW-13', request_matched: true, token: 'new' })
  await vm.checkKey()
  assert.equal(vm.ready.value, true)
})

test('核实日志只列实际变更，原请求和匹配依据保留为上下文', t => {
  const audit = readFileSync(new URL('../src/views/common/AuditLogView.vue', import.meta.url), 'utf8')
  const { content } = compileScript(parse(audit).descriptor, { id: 'audit-verification' })
  const { outputText } = ts.transpileModule(content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const modules = {
    vue: { ...vue, onMounted() {} },
    '@/stores/app': { useAppStore: () => ({ state: { groups: [], people: [] } }) }
  }
  const exports = {}
  runInNewContext(outputText, { exports, require: id => modules[id] ?? {} })
  const scope = vue.effectScope()
  t.after(() => scope.stop())
  const vm = scope.run(() => exports.default.setup({}, { expose() {}, emit() {} }))
  const entry = {
    id: 1, object_type: 'Todo', object_id: '7', action: 'jira_verify',
    before: { sync_state: 'uncertain', request_id: 'request-7', job_id: 5 },
    after: { sync_state: 'synced', title: '核实告警', project_id: 4, resolution: 'link',
      jira_key: 'YWFW-13', request_matched: false, title_matched: true }
  }
  const diff = vm.buildStructuredDiff(entry)
  assert.deepEqual(Array.from(diff.changes, c => c.key).sort(), ['jira_key', 'sync_state'])
  assert.equal(diff.context[0].key, 'resolution')
  const context = Object.fromEntries(diff.context.map(c => [c.key, c.afterText]))
  assert.equal(context.request_id, 'request-7')
  assert.equal(context.request_matched, '网关未提供')
  assert.equal(context.title_matched, '匹配')
  const retry = vm.buildStructuredDiff({ ...entry, after: {
    sync_state: 'queued', title: '核实告警', project_id: 4, resolution: 'resubmit', jira_key: null
  } })
  assert.deepEqual(Array.from(retry.changes, c => c.key), ['sync_state'])
  assert.match(retry.context[0].afterText, /已重新提交/)
})
