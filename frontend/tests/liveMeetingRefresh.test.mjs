import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'

const source = readFileSync(new URL('../src/composables/useLiveMeetingRefresh.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})
const meeting = (status = 'live', task = 'open') => ({
  id: 1, version: 3, status, projects: [{ id: 4, todos: [{ id: 12, status: task }] }]
})

test('条件读取只复用当前场次的快照，不同场次、无快照或已退出的请求不会命中旧数据', async () => {
  const client = readFileSync(new URL('../src/api/client.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(client, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const requests = []
  const replies = [
    new Response(JSON.stringify(meeting()), { headers: { ETag: '"first"' } }),
    new Response(null, { status: 304 }),
    new Response(JSON.stringify(meeting('live', 'done')), { headers: { ETag: '"second"' } }),
    new Response(JSON.stringify({ ...meeting(), id: 2 })),
    new Response(JSON.stringify(meeting())),
    new Response(null, { status: 403 })
  ]
  const modules = { './listReads': { clearListReads() {} }, '@/utils/basePath': { withAppBase: path => '/ops' + path } }
  const exports = {}
  runInNewContext(outputText, {
    exports, require: id => modules[id], URLSearchParams, FormData,
    fetch: async (url, options) => {
      requests.push([url, options.headers['If-None-Match']])
      return replies.shift()
    }
  })
  const { api } = exports
  const initial = await api.getMeeting(1)
  assert.equal(await api.getMeeting(1, undefined, initial), initial)
  const updated = await api.getMeeting(1, undefined, initial)
  assert.equal(updated.projects[0].todos[0].status, 'done')
  assert.equal((await api.getMeeting(2, undefined, updated)).id, 2)
  assert.notEqual(await api.getMeeting(1), initial)
  await assert.rejects(api.getMeeting(1, undefined, updated), { status: 403 })
  assert.deepEqual(requests.map(r => r[1]), [undefined, '"first"', '"first"', undefined, undefined, '"second"'])
  assert.equal(requests[3][0], '/ops/api/meetings/2')
})

class ApiError extends Error {
  constructor(status) { super(); this.status = status }
}

function mount(t, initial = meeting()) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const calls = [], applied = [], errors = []
  const document = Object.assign(new EventTarget(), { hidden: false })
  const current = vue.ref(initial)
  const api = {
    getMeeting(id, signal) {
      return new Promise((resolve, reject) => calls.push({ id, signal, resolve, reject }))
    }
  }
  const modules = { vue, '@/api/client': { api, ApiError } }
  const exports = {}
  runInNewContext(outputText, { exports, require: id => modules[id], document, AbortController, setTimeout, clearTimeout })
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      exports.useLiveMeetingRefresh(() => current.value,
        value => { applied.push(value); current.value = value },
        err => { errors.push(err.status); current.value = null })
      return () => null
    }
  })
  app.mount({})
  let mounted = true
  const unmount = () => {
    if (mounted) app.unmount()
    mounted = false
  }
  t.after(unmount)
  async function tick(ms = 0) {
    await setImmediate()
    t.mock.timers.tick(ms)
    await setImmediate()
  }
  function hide(value) {
    document.hidden = value
    document.dispatchEvent(new Event('visibilitychange'))
  }
  return { calls, current, applied, errors, tick, hide, unmount }
}

test('会中待办独立于会议版本，内容未变时不重填表单，结束后停止读取', async t => {
  const { tick, calls, applied } = mount(t)
  await tick(9999)
  assert.equal(calls.length, 0)
  await tick(1)
  calls[0].resolve(meeting())
  await tick(10000)
  assert.equal(applied.length, 0)
  calls[1].resolve(meeting('live', 'done'))
  await tick(10000)
  assert.deepEqual(applied, [meeting('live', 'done')])
  calls[2].resolve(meeting('ended', 'done'))
  await tick(60000)
  assert.equal(calls.length, 3)
  assert.equal(applied[1].status, 'ended')
})

test('筹备与作废不轮询，已锁定可跟进，隐藏中止，回前台立即补读，离开页面取消', async t => {
  const { tick, hide, calls, current, applied, unmount } = mount(t, meeting('draft'))
  await tick(60000)
  current.value = { ...meeting(), voided_at: '2026-12-01T00:00:00Z' }
  await tick(60000)
  assert.equal(calls.length, 0)
  current.value = meeting('locked')
  await tick(10000)
  hide(true)
  await tick(60000)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].signal.aborted, true)
  hide(false)
  await tick()
  assert.equal(calls.length, 2)
  calls[0].resolve(meeting('ended'))
  calls[1].resolve(meeting())
  await tick(10000)
  assert.deepEqual(applied, [meeting()])
  unmount()
  assert.equal(calls[2].signal.aborted, true)
  calls[2].resolve(meeting('ended'))
  await tick(60000)
  assert.equal(calls.length, 3)
  assert.deepEqual(applied, [meeting()])
})

test('切换会议或手动更新后拒收旧响应，不能让旧版本覆盖新状态', async t => {
  const { tick, calls, current, applied } = mount(t)
  await tick(10000)
  current.value = { ...meeting(), id: 2 }
  calls[0].resolve(meeting('ended'))
  await tick(10000)
  assert.equal(calls[1].id, 2)
  calls[1].resolve(meeting('ended'))
  await tick(10000)
  calls[2].resolve({ ...meeting('ended'), id: 2, version: 2 })
  await tick(10000)
  current.value = { ...meeting('live', 'done'), id: 2 }
  calls[3].resolve({ ...meeting(), id: 2 })
  await tick()
  assert.equal(applied.length, 0)
  assert.equal(current.value.projects[0].todos[0].status, 'done')
})

test('慢响应不叠加，超时与临时错误保留页面并恢复，会议失效停止刷新', async t => {
  const { tick, calls, errors, current } = mount(t)
  await tick(10000)
  await tick(14999)
  assert.equal(calls.length, 1)
  await tick(1)
  assert.equal(calls[0].signal.aborted, true)
  await tick(10000)
  calls[0].resolve(meeting('ended'))
  calls[1].reject(new ApiError(503))
  await tick(10000)
  assert.equal(current.value.status, 'live')
  calls[2].reject(new ApiError(404))
  await tick(60000)
  assert.deepEqual(errors, [404])
  assert.equal(current.value, null)
  assert.equal(calls.length, 3)
})
