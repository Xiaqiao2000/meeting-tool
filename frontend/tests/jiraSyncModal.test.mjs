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

// 真实弹窗 setup、共享 composable 和 Vue 响应式生命周期，接口和子组件全部在内存中替代。
const source = readFileSync(new URL('../src/components/JiraSyncModal.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'jira-sync' })
const { outputText } = ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

const composableSource = readFileSync(
  new URL('../src/composables/useJiraGatewayOptions.ts', import.meta.url),
  'utf8'
)
const { outputText: composableOutputText } = ts.transpileModule(composableSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

class MockApiError extends Error {
  constructor(message, status, data) {
    super(message)
    this.status = status
    this.data = data
  }
  get reference() {
    return ''
  }
}

function mountModal(t, opts = {}) {
  const props = vue.reactive({ open: false, todos: [], remediation: undefined })
  const requests = []
  const toasts = []
  const store = {
    state: { people: ['demo'] },
    personOf: () => ({ active: true, role: 'member' }),
    personName: id => id,
    isPickerHiddenPerson: () => false,
    filterSelectableMemberIds: ids => ids,
    refreshCatalog: async () => {},
    toast(msg, type) { toasts.push({ msg, type }) },
    notifyError(err) { throw err }
  }
  const api = {
    listJiraSystems: opts.listJiraSystems || (async () => ({
      configured: opts.systemsConfigured ?? true,
      systems: opts.systems || []
    })),
    listProjects: async () => (opts.projects || [1, 2].map(id => ({ id, name: '项目' + id, reporter: 'demo' }))),
    getJiraCreateOptions: async () => ({
      categories: opts.categories || ['演示'],
      default_project_key: opts.defaultProjectKey || 'YWFW',
      create_url_configured: opts.createUrlConfigured ?? true
    }),
    listTodos: async () => props.todos,
    getEventRemediation: opts.getEventRemediation || (async () => ({
      event: opts.remediationEvent || {},
      tasks: props.todos
    })),
    submitJira: async (ids, options, meetingId, openOnly) => { requests.push({ kind: 'submit', ids, options, openOnly }); return [] },
    retryJira: async (ids) => { requests.push({ kind: 'retry', ids }); return [] },
    submitRemediationJira: async (project, event, id, version, retry, options) => {
      requests.push({ kind: 'remediation', project, event, id, version, retry, options })
      return { todo_id: id, state: 'linked' }
    }
  }
  const modules = {
    vue,
    '@/api/client': { api, ApiError: MockApiError },
    '@/stores/app': { useAppStore: () => store },
    '@/utils/format': format,
    '@/utils/jiraActions': actions,
    '@/composables/useClientPagination': pagination
  }
  const composableExports = {}
  runInNewContext(composableOutputText, {
    exports: composableExports,
    require: id => modules[id]
  })
  modules['@/composables/useJiraGatewayOptions'] = composableExports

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
  return { vm, requests, toasts, open, close, props }
}

const row = (id, project_id, jira_gateway = false, extra = {}) => ({
  id, project_id, jira_gateway, title: '演示', description: '原文' + project_id, assignee: 'demo',
  sync_state: 'unlinked', jira_key: null, start_date: '2026-01-01', end_date: '2026-01-02',
  ...extra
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

const SYNTH_SYSTEMS = [
  { systemId: 'PAY_CORE', systemName: '支付核心系统' },
  { systemId: 'SETTLE_V2', systemName: '清算中心' }
]

test('整改待办匹配事件系统、分类为脚本开发且支持手动修改，异步加载不覆盖用户手工选择', async t => {
  // 1) 按系统 ID 匹配，可手动修改
  const m1 = mountModal(t, { systems: SYNTH_SYSTEMS, categories: ['脚本开发', '演示'] })
  await m1.open(
    [row(1, 2, true, { system: 'pay_core' })],
    { ...remediation, eventSystem: 'pay_core' }
  )
  assert.equal(m1.vm.draft.value[1].project_key, 'PAY_CORE')
  assert.equal(m1.vm.draft.value[1].category, '脚本开发')
  assert.equal(m1.vm.remediationEventSystem.value, 'pay_core')
  m1.vm.draft.value[1].project_key = 'SETTLE_V2'
  m1.vm.onProjectKeyChange(1)
  m1.vm.draft.value[1].category = '演示'
  await m1.vm.runSubmit()
  assert.equal(m1.requests.length, 1)
  assert.equal(m1.requests[0].options.project_key, 'SETTLE_V2')

  // 2) 目录延迟返回时不覆盖用户已修改值
  let resolveSystems
  const deferredSystems = new Promise(resolve => { resolveSystems = resolve })
  const m2 = mountModal(t, { listJiraSystems: () => deferredSystems })
  await m2.open(
    [row(1, 2, true, { system: '支付核心系统' })],
    { ...remediation, eventSystem: '支付核心系统' }
  )
  assert.equal(m2.vm.draft.value[1].project_key, '')
  m2.vm.draft.value[1].project_key = 'SETTLE_V2'
  m2.vm.onProjectKeyChange(1)
  resolveSystems({ configured: true, systems: SYNTH_SYSTEMS })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(m2.vm.draft.value[1].project_key, 'SETTLE_V2')
})

test('整改待办 system 缺失或不匹配时不回填 YWFW 且阻断空系统提交', async t => {
  const { vm, requests, open, close } = mountModal(t, { systems: SYNTH_SYSTEMS })

  // 缺失 system
  await open([row(1, 2, true)], { ...remediation, eventSystem: '' })
  assert.equal(vm.draft.value[1].project_key, '')
  assert.equal(vm.rowSystemResolution(vm.displayRows.value[0].todo)?.status, 'missing')
  vm.draft.value[1].category = '演示'
  await vm.runSubmit()
  assert.equal(requests.length, 0)
  assert.equal(vm.fieldErrors.value[1]?.project_key, '请选择系统ID')

  // 不匹配目录的 system
  await close()
  await open([row(1, 2, true, { system: '未知模拟系统' })], { ...remediation, eventSystem: '未知模拟系统' })
  assert.equal(vm.draft.value[1].project_key, '')
  assert.equal(vm.rowSystemResolution(vm.displayRows.value[0].todo)?.status, 'unmatched')
  vm.draft.value[1].category = '演示'
  await vm.runSubmit()
  assert.equal(requests.length, 0)
  assert.equal(vm.fieldErrors.value[1]?.project_key, '请选择系统ID')

  // 手动选择目录系统后可提交
  vm.draft.value[1].project_key = 'PAY_CORE'
  vm.onProjectKeyChange(1)
  await vm.runSubmit()
  assert.equal(requests.length, 1)
  assert.equal(requests[0].options.project_key, 'PAY_CORE')
})

test('普通待办仍回落 defaultProjectKey（YWFW），失败重试与未配置阻断符合预期', async t => {
  // 普通待办回落 YWFW
  const m1 = mountModal(t, { systems: SYNTH_SYSTEMS, defaultProjectKey: 'YWFW' })
  await m1.open([row(1, 1, true)])
  assert.equal(m1.vm.draft.value[1].project_key, 'YWFW')
  m1.vm.draft.value[1].project_key = ''
  m1.vm.draft.value[1].category = '演示'
  await m1.vm.runSubmit()
  assert.equal(m1.requests.length, 1)
  assert.equal(m1.requests[0].options[1].project_key, 'YWFW')

  // 未配置建单时阻断首次提交，但失败重试仍直接走 submitRemediationJira(retry=true)
  const m2 = mountModal(t, { systems: SYNTH_SYSTEMS, createUrlConfigured: false })
  await m2.open(
    [row(1, 2, true, { system: 'PAY_CORE' })],
    { ...remediation, eventSystem: 'PAY_CORE', jiraCreateConfigured: false }
  )
  assert.match(m2.vm.confirmDisabledReason.value, /尚未配置/)
  m2.vm.draft.value[1].category = '演示'
  await m2.vm.runSubmit(false)
  assert.equal(m2.requests.length, 0)

  // 失败重试无需补填选项且照常提交 retry=true
  await m2.close()
  await m2.open(
    [row(1, 2, true, { sync_state: 'failed' })],
    { ...remediation, eventSystem: '' }
  )
  await m2.vm.runSubmit(true, [1])
  assert.equal(m2.requests.length, 1)
  assert.equal(m2.requests[0].retry, true)
  assert.equal(m2.requests[0].options, undefined)
})

test('refreshTodoStates 拉取整改详情时透传 event.system 补齐缺失系统', async t => {
  const { vm, open } = mountModal(t, {
    systems: SYNTH_SYSTEMS,
    getEventRemediation: async () => ({
      event: { id: 3, system: '清算中心' },
      tasks: [row(1, 2, true, { system: '' })]
    })
  })
  await open([row(1, 2, true)], { ...remediation, eventSystem: '' })
  assert.equal(vm.draft.value[1].project_key, '')
  await vm.refreshTodoStates(false)
  assert.equal(vm.displayRows.value[0].todo.system, '清算中心')
  assert.equal(vm.draft.value[1].project_key, 'SETTLE_V2')
})

test('刷新事件系统时替换旧预填，未匹配则清空，并保留用户选定的系统', async t => {
  let system = '清算中心'
  const { vm, open } = mountModal(t, {
    systems: SYNTH_SYSTEMS,
    getEventRemediation: async () => ({ event: { id: 3, system }, tasks: [row(1, 2, true, { system })] })
  })
  await open([row(1, 2, true, { system: 'PAY_CORE' })], { ...remediation, eventSystem: 'PAY_CORE' })
  assert.equal(vm.draft.value[1].project_key, 'PAY_CORE')
  await vm.refreshTodoStates()
  assert.equal(vm.draft.value[1].project_key, 'SETTLE_V2')
  system = '未知系统'
  await vm.refreshTodoStates()
  assert.equal(vm.draft.value[1].project_key, '')
  vm.draft.value[1].project_key = 'PAY_CORE'
  vm.onProjectKeyChange(1)
  system = '清算中心'
  await vm.refreshTodoStates()
  assert.equal(vm.draft.value[1].project_key, 'PAY_CORE')
})

test('没有直连配置时，普通与整改入口均禁止提交新建单请求', async t => {
  for (const context of [undefined, remediation]) {
    const { vm, requests, open } = mountModal(t, { createUrlConfigured: false })
    await open([row(1, 2, false)], context)
    assert.match(vm.confirmDisabledReason.value, /未配置|尚未配置/)
    await vm.runSubmit()
    assert.deepEqual(requests, [])
  }
})

test('已关联直连工单只展示状态，不因无需加载的建单配置隐藏汇总', async t => {
  for (const context of [undefined, { ...remediation, jiraCreateConfigured: false }]) {
    const { vm, open } = mountModal(t, { createUrlConfigured: false })
    await open([row(1, 2, false, { sync_state: 'synced', jira_key: 'DEMO-12' })], context)
    assert.equal(vm.confirmDisabledReason.value, '')
    assert.equal(vm.unsubmittedIds.value.length, 0)
    assert.equal(vm.failedIds.value.length, 0)
  }
})

test('网关分类不含脚本开发时，整改待办弹窗加载选项后自动清理非法默认分类', async t => {
  const { vm, open } = mountModal(t, { systems: SYNTH_SYSTEMS, categories: ['演示', '故障整改'] })
  await open([row(1, 2, true)], { ...remediation, eventSystem: '' })
  assert.equal(vm.draft.value[1].project_key, '')
  assert.equal(vm.draft.value[1].category, '')
  assert.equal(vm.batchCategory.value, '')
})
