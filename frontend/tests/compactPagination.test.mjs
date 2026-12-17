import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/CompactPagination.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'pagination', inlineTemplate: true })
const { outputText } = ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})
const exports = {}
runInNewContext(outputText, { exports, require: id => id === 'vue' ? vue : undefined })

function pagination(options) {
  const props = vue.reactive({ page: 1, pageSize: 10, total: 42, showTotal: true, hideSinglePage: true, ...options })
  const events = []
  const render = exports.default.setup(props, { emit: (...args) => events.push(args) })
  function nodes(node) {
    return [node, ...(Array.isArray(node.children) ? node.children.flatMap(nodes) : [])]
  }
  const find = type => nodes(render({}, [])).filter(node => node.type === type)
  return { props, events, find }
}

test('未指定滑条或只有一页时保留原有分页控件', () => {
  const ordinary = pagination({ pageSizes: [10, 20] })
  assert.equal(ordinary.find('input').length, 0)
  assert.equal(ordinary.find('select').length, 1)
  assert.equal(ordinary.find('button').length, 7)
  const single = pagination({ sliderLabel: '选择页码', total: 8, hideSinglePage: false })
  assert.equal(single.find('input').length, 0)
  assert.equal(single.find('b')[0].children, '8')
})

test('拖动逐页请求切换，页码与上下页按钮同步，删减数据后收起滑条', () => {
  const { props, events, find } = pagination({ sliderLabel: '验收里程碑待办页码', compact: true })
  const slider = () => find('input')[0].props
  assert.equal(slider().type, 'range')
  assert.equal(slider()['aria-label'], props.sliderLabel)
  assert.deepEqual([slider().min, slider().max, slider().step, slider().value].map(Number), [1, 5, 1, 1])
  slider().onInput({ target: { valueAsNumber: 4 } })
  props.page = 4
  assert.equal(slider().value, 4)
  assert.equal(find('b')[1].children, '4')
  slider().onInput({ target: { valueAsNumber: 4 } })
  find('button').at(-1).props.onClick()
  assert.deepEqual(events, [['update:page', 4], ['update:page', 5]])
  props.total = 16
  assert.equal(slider().max, 2)
  assert.equal(slider().value, 2)
  props.total = 10
  assert.equal(find('input').length, 0)
})
