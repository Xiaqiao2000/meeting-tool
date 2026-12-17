import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { setImmediate } from 'node:timers/promises'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// 编译实际管理页和子面板，接口、路由、浏览器事件均在内存中模拟。
const compiled = new Map()
function mount(t, name, store, client, props = {}, inlineTemplate = false, context = {}) {
  const key = name + inlineTemplate
  if (!compiled.has(key)) {
    const source = readFileSync(new URL('../src/views/common/' + name + '.vue', import.meta.url), 'utf8')
    const { content } = compileScript(parse(source).descriptor, { id: name, inlineTemplate })
    compiled.set(key, ts.transpileModule(content, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS }
    }).outputText)
  }
  const modules = {
    vue,
    '@/api/client': client,
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useClientPagination': { useClientPagination: () => ({}) },
    'vue-router': {
      useRoute: () => ({ query: { tab: 'assistant' } }), useRouter: () => ({}),
      onBeforeRouteLeave() {}, onBeforeRouteUpdate() {}
    },
    './ModelConnections.vue': { default: { name: 'ModelConnections' } },
    './AssistantRulesPanel.vue': { default: { name: 'AssistantRulesPanel' } }
  }
  const exports = {}
  runInNewContext(compiled.get(key), {
    exports, require: id => modules[id] ?? {}, AbortController,
    window: { confirm: () => true, addEventListener() {}, removeEventListener() {} }
  })
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}
  })
  let model
  const app = renderer.createApp({
    setup() {
      model = exports.default.setup(props, { expose() {}, emit() {}, ...context })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  return model
}

function session(role) {
  const state = vue.reactive({ user: { id: role, role } })
  const store = {
    state,
    isManager: vue.computed(() => ['sre', 'admin'].includes(state.user?.role)),
    isDedicatedAdmin: vue.computed(() => state.user?.role === 'admin'),
    refreshCatalog() {}, onLiveSync() {}, toast() {}
  }
  const calls = []
  const writing = {
    version: 1, scenes: [{ key: 'report', enabled: false }],
    schedules: [{ key: 'daily', enabled: false, time: '08:00' }]
  }
  const rules = {
    version: 'v2', agent: '工具规则', business: '业务规则',
    history: [{ version: 'v1', agent: '旧工具规则', business: '旧业务规则' }]
  }
  const client = {
    ApiError: class extends Error {
      constructor(status) { super('无权限'); this.status = status }
    },
    api: {
      async getSystemStatus() { return { items: [] } },
      async getWritingSettings() { calls.push('writing'); return writing },
      async saveWritingSettings(payload) { calls.push(payload); return writing }
    },
    async apiRequest(path, { body }) {
      assert.equal(path, '/api/assistant/rules')
      calls.push(body ?? 'rules')
      return body?.action === 'preview' ? { label: '调试结果' } : rules
    }
  }
  return { store, calls, client, writing }
}

for (const role of ['sre', 'admin']) {
  test(role + ' 可直达助手规则、切换写作策略，保存场景及自动草稿计划', async t => {
    const { store, calls, client } = session(role)
    const page = mount(t, 'AdminSettingsView', store, client)
    assert.equal(page.activeTab.value, 'assistant')
    const render = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'rules' }, true)
    const tree = render({}, [])
    assert.equal(tree.children[1].type.name, 'AssistantRulesPanel')
    assert.equal(typeof tree.children[1].props.onAccessDenied, 'function')
    const tabs = tree.children[0].children
    assert.equal(tabs.length, 3)
    tabs[1].props.onClick()
    assert.equal(render({}, []).children[1].props.class, 'panel writing-panel')
    const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'writing' })
    await setImmediate()
    assert.equal(panel.activeSubTab.value, 'writing')
    panel.setAllWritingScenes(true)
    panel.writingSchedules.value[0].enabled = true
    await panel.saveWriting()
    assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), {
      version: 1, enabled_scenes: ['report'], schedules: [{ key: 'daily', enabled: true, time: '08:00' }]
    })
  })

  test(role + ' 可带入历史、调试、保存及恢复默认助手规则', async t => {
    const { store, calls, client } = session(role)
    const panel = mount(t, 'AssistantRulesPanel', store, client)
    await setImmediate()
    panel.viewing.value = panel.saved.value.history[0]
    panel.restoreRevision()
    assert.equal(panel.draft.agent, '旧工具规则')
    await panel.run('preview')
    assert.equal(panel.result.value.label, '调试结果')
    await panel.run('save')
    await panel.run('reset')
    assert.deepEqual(calls.map(row => row.action ?? row), ['rules', 'preview', 'save', 'reset'])
    assert.equal(calls[2].version, 'v2')
    assert.equal(calls[2].business, '旧业务规则')
  })
}

test('普通成员无法直达、挂载管理内容或请求规则及写作配置', async t => {
  const { store, calls, client } = session('member')
  assert.equal(mount(t, 'AdminSettingsView', store, client).activeTab.value, 'status')
  const render = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'rules' }, true)
  assert.equal(render({}, []).type, vue.Comment)
  const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'rules' })
  panel.switchSubTab('writing')
  assert.equal(panel.activeSubTab.value, 'connections')
  await panel.loadWritingSettings()
  await panel.saveWriting()
  const rules = mount(t, 'AssistantRulesPanel', store, client)
  await rules.run('load')
  assert.deepEqual(calls, [])
})

test('同账号资料刷新保留未保存修改，接口拒绝访问时清空配置和历史', async t => {
  const { store, client } = session('sre')
  const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'writing' })
  const rules = mount(t, 'AssistantRulesPanel', store, client)
  await setImmediate()
  panel.setAllWritingScenes(true)
  rules.draft.agent = '临时修改'
  rules.viewing.value = rules.saved.value.history[0]
  store.state.user = { ...store.state.user, name: '新昵称' }
  assert.equal(panel.writingDirty.value, true)
  assert.equal(rules.draft.agent, '临时修改')
  client.apiRequest = client.api.saveWritingSettings = async () => { throw new client.ApiError(403) }
  await Promise.all([rules.run('save'), panel.saveWriting()])
  assert.equal(rules.saved.value, null)
  assert.equal(rules.viewing.value, null)
  assert.equal(rules.draft.agent, '')
  assert.equal(panel.writingSaved.value, null)
  assert.equal(panel.writingScenes.value.length, 0)
  assert.equal(panel.writingSchedules.value.length, 0)
})

test('初次读取写作策略遭拒时，两页均显示刷新提示，模型接入不受影响', async t => {
  const { store, client } = session('sre')
  client.api.getWritingSettings = async () => { throw new client.ApiError(403) }
  const render = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'rules' }, true)
  await setImmediate()
  const tabs = render({}, []).children[0].children
  for (const tab of [tabs[2], tabs[1]]) {
    tab.props.onClick()
    const message = render({}, []).children[1]
    assert.equal(message.props.role, 'alert')
    assert.match(message.children, /权限.*刷新/)
  }
  tabs[0].props.onClick()
  assert.equal(render({}, []).children[1].type.name, 'ModelConnections')
})

for (const status of [401, 403]) {
  test('写作保存期间进入规则页，仅写作返回 ' + status + ' 时清空规则、历史和在途调试', async t => {
    const { store, client } = session('sre')
    const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'writing' })
    await setImmediate()
    let rejectSave, finishPreview
    client.api.saveWritingSettings = () => new Promise((_, reject) => { rejectSave = reject })
    const saving = panel.saveWriting()
    panel.switchSubTab('rules')
    const rules = mount(t, 'AssistantRulesPanel', store, client, {}, false, {
      expose: value => { panel.rulesPanelRef.value = vue.markRaw(value) }
    })
    await setImmediate()
    rules.viewing.value = rules.saved.value.history[0]
    client.apiRequest = () => new Promise(resolve => { finishPreview = resolve })
    const preview = rules.run('preview')
    rejectSave(new client.ApiError(status))
    await saving
    assert.equal(rules.saved.value, null)
    assert.equal(rules.viewing.value, null)
    assert.equal(rules.draft.agent, '')
    assert.equal(rules.question.value, '')
    assert.equal(rules.signal.aborted, true)
    assert.match(panel.accessError.value, status === 403 ? /权限.*刷新/ : /重新登录/)
    finishPreview({ label: '迟到调试' })
    await preview
    assert.equal(rules.result.value, null)
  })

  test('仅规则返回 ' + status + ' 时清空写作策略和计划，阻止迟到的读取结果', async t => {
    const { store, client, writing } = session('sre')
    const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'rules' })
    const rules = mount(t, 'AssistantRulesPanel', store, client, {}, false, {
      emit(event, code) {
        assert.equal(event, 'accessDenied')
        panel.handleAccessDenied(code)
      }
    })
    await setImmediate()
    assert.equal(panel.writingSchedules.value.length, 1)
    let finishLoad, pendingSignal
    client.api.getWritingSettings = signal => new Promise(resolve => {
      pendingSignal = signal
      finishLoad = resolve
    })
    const loading = panel.loadWritingSettings()
    client.apiRequest = async () => { throw new client.ApiError(status) }
    await rules.run('preview')
    assert.equal(panel.writingSaved.value, null)
    assert.equal(panel.writingSchedules.value.length, 0)
    assert.equal(panel.writingScenes.value.length, 0)
    assert.equal(pendingSignal.aborted, true)
    assert.match(panel.accessError.value, status === 403 ? /权限.*刷新/ : /重新登录/)
    finishLoad(writing)
    await loading
    assert.equal(panel.writingSaved.value, null)
  })
}

for (const next of [{ id: 'sre', role: 'member' }, { id: 'other', role: 'sre' }]) {
  test('SRE ' + (next.role === 'member' ? '降权' : '切账号') + ' 后立即清空旧数据，丢弃迟到的调试和保存结果', async t => {
    const { store, client, writing } = session('sre')
    const panel = mount(t, 'AssistantSettingsPanel', store, client, { initialSubTab: 'writing' })
    const rules = mount(t, 'AssistantRulesPanel', store, client)
    await setImmediate()
    rules.viewing.value = rules.saved.value.history[0]
    rules.question.value = '测试问题'
    rules.testModelId.value = 'test-model'
    let finishPreview, finishSave
    client.apiRequest = () => new Promise(resolve => { finishPreview = resolve })
    client.api.saveWritingSettings = () => new Promise(resolve => { finishSave = resolve })
    const pending = [rules.run('preview'), panel.saveWriting()]
    store.state.user = next
    assert.equal(rules.saved.value, null)
    assert.equal(rules.viewing.value, null)
    assert.equal(rules.draft.agent, '')
    assert.equal(rules.question.value, '')
    assert.equal(rules.testModelId.value, '')
    assert.equal(panel.writingSchedules.value.length, 0)
    finishPreview({ label: '迟到结果' })
    finishSave(writing)
    await Promise.all(pending)
    assert.equal(rules.result.value, null)
    assert.equal(panel.writingSaved.value, null)
  })
}
