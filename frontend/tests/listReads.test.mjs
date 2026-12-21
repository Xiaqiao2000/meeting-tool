import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'

const source = readFileSync(new URL('../src/api/listReads.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
})

function loadCache(clone) {
  const exports = {}
  runInNewContext(outputText, {
    exports, structuredClone: clone,
    require: id => {
      assert.equal(id, '@/utils/basePath')
      return { appBasePath: () => '/meeting/' }
    }
  })
  return exports
}

for (const clone of [undefined, structuredClone]) {
  const mode = clone ? '原生复制' : 'Chrome 80'
  test(`${mode} 下首次请求、并发读取和导航命中共享请求但分别持有数据`, async () => {
    const { readList } = loadCache(clone)
    const source = [{ id: 1, items: [{ title: '检查告警', blocked: false, due: null }] }]
    let requests = 0
    const fetchList = async () => { requests++; return source }
    const read = mode => readList('/api/projects', mode, 'a', fetchList)
    const [first, second] = await Promise.all([read('fresh'), read('fresh')])
    first[0].items[0].title = '本地编辑'
    second[0].items.push({ title: '新增' })
    const cached = await read('navigation')
    assert.equal(requests, 1)
    assert.equal(second[0].items[0].title, '检查告警')
    assert.equal(cached[0].items.length, 1)
    assert.equal(cached[0].items[0].title, '检查告警')
    assert.equal(cached[0].items[0].due, null)
    assert.equal(cached[0].items[0].blocked, false)
    assert.notEqual(cached[0].items[0], source[0].items[0])
  })

  test(`${mode} 下登录预载的列表可安全编辑，切换会话后重新请求`, async () => {
    const { seedList, readList } = loadCache(clone)
    const projects = [{ system: '样例系统', events: [{ id: 8 }] }]
    seedList('/api/projects', 'a', projects)
    const view = await readList('/api/projects', 'navigation', 'a', () => assert.fail('应使用预载数据'))
    view[0].events.length = 0
    assert.equal(projects[0].events.length, 1)
    const next = await readList('/api/projects', 'navigation', 'b', async () => [])
    assert.equal(next.length, 0)
  })
}
