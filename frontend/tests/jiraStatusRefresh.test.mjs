import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'

// 使用真实的请求组装、Vue 响应式和挂载周期。在内存中模拟浏览器、时钟和站内响应。
function compile(file) {
  const source = readFileSync(new URL('../src/' + file, import.meta.url), 'utf8')
  return ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
}
const client = compile('api/client.ts')
const refresh = compile('composables/useJiraStatusRefresh.ts')

function mount(t, initial) {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] })
  const calls = []
  const pendingTimers = new Set()
  const document = Object.assign(new EventTarget(), { hidden: false })
  const rows = vue.ref(initial)
  const env = {
    document, Date, AbortController, URLSearchParams, FormData,
    setTimeout(callback, delay) {
      const id = setTimeout(() => { pendingTimers.delete(id); callback() }, delay)
      pendingTimers.add(id)
      return id
    },
    clearTimeout(id) {
      pendingTimers.delete(id)
      clearTimeout(id)
    },
    fetch(url, options) {
      return new Promise((resolve, reject) => calls.push({
        url, options, reject, respond: (todos = [], tasks = []) => resolve({
          ok: true, status: 200, text: async () => JSON.stringify({ todos, tasks })
        })
      }))
    }
  }
  const modules = { vue, './listReads': {}, '@/utils/basePath': { withAppBase: path => '/ops' + path } }
  function load(source) {
    const exports = {}
    runInNewContext(source, { ...env, exports, require: id => modules[id] })
    return exports
  }
  modules['@/api/client'] = load(client)
  const { useJiraStatusRefresh } = load(refresh)
  let revision = 0
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      useJiraStatusRefresh(() => rows.value, () => revision)
      return () => null
    }
  })
  app.mount({})
  let mounted = true
  function unmount() {
    if (mounted) app.unmount()
    mounted = false
    assert.equal(pendingTimers.size, 0, '卸载必须清除轮询和请求超时计时器')
  }
  t.after(unmount)
  async function tick(ms = 0) {
    await vue.nextTick()
    t.mock.timers.tick(ms)
    await new Promise(resolve => setImmediate(resolve))
  }
  function hide(hidden) {
    document.hidden = hidden
    document.dispatchEvent(new Event('visibilitychange'))
  }
  return { calls, rows, tick, hide, unmount, invalidate: () => revision++ }
}

const row = (id, key = 'DEMO-' + id) => ({
  id, jira_key: key, jira_status: '初始', sync_state: 'synced', sync_error: '', version: 4,
  assignee: 'local', jira_assignee_name: '原记录', description: '未提交草稿', status: 'open'
})

test('间隔 60 秒只读已关联 ID，普通和整改同号独立更新，不覆盖本地字段', async t => {
  const { rows, calls, tick } = mount(t, { todos: [row(1), row(2, null)], tasks: [row(1)] })
  const original = rows.value.todos[0]
  await tick(59999)
  assert.equal(calls.length, 0)
  await tick(1)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/ops/api/jira/statuses?todo_ids=1&task_ids=1')
  assert.equal(calls[0].options.method, 'GET')
  assert.equal(calls[0].options.cache, 'no-store')
  calls[0].respond([{ ...row(1), jira_status: '验收中', description: '替换', version: 8, status: 'done', assignee: 'other', jira_assignee_name: '其他' }],
    [{ ...row(1), jira_status: '上次结果', sync_error: '查单失败' }])
  await tick()
  assert.equal(rows.value.todos[0], original)
  assert.deepEqual(original, { ...row(1), jira_status: '验收中' })
  assert.equal(rows.value.tasks[0].jira_status, '上次结果')
  assert.equal(rows.value.tasks[0].sync_error, '查单失败')
  await tick(60000)
  assert.equal(calls.length, 2)
})

test('无工单、隐藏页、卸载都不刷；回到前台只补一次，旧响应无效', async t => {
  const { rows, calls, tick, hide, unmount } = mount(t, { todos: [row(1, null)] })
  await tick(120000)
  assert.equal(calls.length, 0)
  hide(true)
  rows.value = { tasks: [row(5)] }
  await tick(120000)
  assert.equal(calls.length, 0)
  hide(false)
  await tick()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/ops/api/jira/statuses?task_ids=5')
  hide(true)
  assert.ok(calls[0].options.signal.aborted)
  calls[0].respond([], [{ ...row(5), jira_status: '旧' }])
  await tick(120000)
  assert.equal(calls.length, 1)
  assert.equal(rows.value.tasks[0].jira_status, '初始')
  hide(false)
  await tick()
  assert.equal(calls.length, 2)
  unmount()
  assert.ok(calls[1].options.signal.aborted)
  calls[1].respond([], [{ ...row(5), jira_status: '旧' }])
  await tick(120000)
  assert.equal(calls.length, 2)
  assert.equal(rows.value.tasks[0].jira_status, '初始')
})

test('每批合计不超过 100，串行且慢请求不重叠，失败后保留原值', async t => {
  const todos = Array.from({ length: 98 }, (_, i) => row(i + 1))
  const { calls, rows, tick } = mount(t, { todos, tasks: [row(1), row(2), row(3)] })
  await tick(60000)
  assert.ok(calls[0].url.endsWith('&task_ids=1%2C2'))
  await tick(14999)
  assert.equal(calls.length, 1)
  calls[0].respond([{ ...row(1), jira_status: '更新' }])
  await tick()
  assert.equal(calls[1].url, '/ops/api/jira/statuses?task_ids=3')
  await tick(14999)
  assert.equal(calls.length, 2)
  assert.equal(calls[1].options.signal.aborted, false)
  calls[1].reject(new Error('模拟中断'))
  await tick()
  assert.equal(rows.value.todos[0].jira_status, '初始')
  await tick(30001)
  assert.equal(calls.length, 2)
  await tick(1)
  assert.equal(calls.length, 3)
})

test('15 秒取消无响应请求，即使请求忽略 abort 也能按分钟恢复并丢弃迟到结果', async t => {
  const { calls, rows, tick } = mount(t, { todos: [row(1)] })
  await tick(60000)
  await tick(14999)
  assert.equal(calls[0].options.signal.aborted, false)
  await tick(1)
  assert.equal(calls[0].options.signal.aborted, true)
  await tick(44999)
  assert.equal(calls.length, 1)
  await tick(1)
  assert.equal(calls.length, 2)
  assert.notEqual(calls[0].options.signal, calls[1].options.signal)
  calls[1].respond([{ ...row(1), jira_status: '恢复后' }])
  await tick()
  calls[0].respond([{ ...row(1), jira_status: '迟到' }])
  await tick()
  assert.equal(rows.value.todos[0].jira_status, '恢复后')
})

test('隐藏页面取消请求时 fetch 拒绝为 AbortError，保留旧值并按原周期恢复', async t => {
  const initial = { ...row(5), sync_error: '查单失败' }
  const { calls, rows, tick, hide } = mount(t, { tasks: [initial] })
  await tick(60000)
  const first = calls[0]
  const errors = []
  first.options.signal.addEventListener('abort', () => {
    errors.push(first.options.signal.reason.name)
    first.reject(first.options.signal.reason)
  }, { once: true })
  await tick(3000)
  hide(true)
  await tick()
  assert.deepEqual(errors, ['AbortError'])
  assert.deepEqual(rows.value.tasks[0], { ...row(5), sync_error: '查单失败' })
  hide(false)
  await tick(56999)
  assert.equal(calls.length, 1)
  await tick(1)
  assert.equal(calls.length, 2)
  assert.equal(calls[1].options.signal.aborted, false)
  calls[1].respond([], [{ ...row(5), jira_status: '已恢复' }])
  await tick()
  assert.deepEqual(rows.value.tasks[0], { ...row(5), jira_status: '已恢复' })
})

test('请求自行抛出 AbortError 或网络错误均不覆盖状态、不提前重试', async t => {
  const { calls, rows, tick } = mount(t, { todos: [row(1)] })
  await tick(60000)
  for (const error of [new DOMException('请求取消', 'AbortError'), new TypeError('网络断开')]) {
    const count = calls.length
    const request = calls.at(-1)
    request.reject(error)
    await tick()
    assert.deepEqual(rows.value.todos[0], row(1))
    await tick(59999)
    assert.equal(calls.length, count)
    assert.equal(request.options.signal.aborted, false)
    await tick(1)
    assert.equal(calls.length, count + 1)
  }
  calls[2].respond([{ ...row(1), jira_status: '已恢复' }])
  await tick()
  assert.deepEqual(rows.value.todos[0], { ...row(1), jira_status: '已恢复' })
})

test('串行读数跨过一个周期后才失败，不追补积压轮次，失败后等满 60 秒', async t => {
  const todos = Array.from({ length: 501 }, (_, i) => row(i + 1))
  const { calls, rows, tick } = mount(t, { todos })
  await tick(60000)
  for (let i = 0; i < 5; i++) {
    await tick(12500)
    assert.equal(calls.length, i + 1)
    assert.equal(calls[i].options.signal.aborted, false)
    calls[i].respond([{ ...row(i * 100 + 1), jira_status: '未完成整批' }])
    await tick()
  }
  assert.equal(calls.length, 6)
  calls[5].reject(new Error('最后一批失败'))
  await tick()
  assert.equal(rows.value.todos[0].jira_status, '初始')
  await tick(59999)
  assert.equal(calls.length, 6)
  await tick(1)
  assert.equal(calls.length, 7)
})

test('切页同号、同 ID 换单、本地保存及新读数均不会被迟到结果覆盖', async t => {
  const { calls, rows, tick, invalidate } = mount(t, { todos: [row(1)] })
  await tick(60000)
  const prior = rows.value.todos[0]
  rows.value = { todos: [row(1)] }
  await tick()
  assert.ok(calls[0].options.signal.aborted)
  const older = { ...row(1), jira_status: '旧响应' }
  calls[0].respond([older])
  await tick()
  assert.equal(prior.jira_status, '初始')
  const current = rows.value.todos[0]
  assert.equal(current.jira_status, '初始')
  await tick(60000)
  calls[1].respond([{ ...older, jira_key: 'OTHER-1' }])
  await tick()
  assert.equal(current.jira_status, '初始')
  await tick(60000)
  invalidate()
  calls[2].respond([older])
  await tick()
  assert.equal(current.jira_status, '初始')
  await tick(60000)
  current.jira_status = '刚更新'
  calls[3].respond([older])
  await tick()
  assert.equal(current.jira_status, '刚更新')
})

test('仅跳过本地有较新版本及无权返回的记录，同批其他行照常更新', async t => {
  const { rows, calls, tick } = mount(t, { todos: [row(1), row(2), row(3)] })
  await tick(60000)
  rows.value.todos[0].version++
  calls[0].respond([{ ...row(1), jira_status: '迟到结果' }, { ...row(2), jira_status: '已验收' }])
  await tick()
  assert.equal(rows.value.todos[0].version, 5)
  assert.deepEqual(rows.value.todos.map(t => t.jira_status), ['初始', '已验收', '初始'])
})
