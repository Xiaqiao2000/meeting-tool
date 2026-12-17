import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/JiraSystemPicker.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'jira-picker', inlineTemplate: true })
const { outputText } = ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

// 真实模板和事件绑定。模拟菜单获得焦点后，focus() 会同步触发输入框的 focus 处理器。
function mount(t) {
  let active
  const changes = []
  const selected = vue.ref('ALPHA')
  class Element {
    children = []
    style = {}
    getBoundingClientRect() { return { left: 10, top: 20, bottom: 50 } }
    contains(el) { return el === this || this.children.some(child => child.contains(el)) }
    focus() {
      if (this === active) return
      const previous = active
      active = this
      previous?.onBlur?.({ relatedTarget: this })
      previous?.onFocusout?.({ relatedTarget: this })
      this.onFocus?.()
    }
    select() { this.selection = this.value }
    type(value) {
      this.value = value
      this.onInput({ target: this })
    }
  }
  const exports = {}
  runInNewContext(outputText, {
    exports, require: () => vue, Node: Element, HTMLElement: Element,
    window: new EventTarget(), innerWidth: 1280, innerHeight: 800
  })
  const renderer = vue.createRenderer({
    createElement: () => vue.markRaw(new Element()), createText: () => new Element(), createComment: () => new Element(),
    patchProp(el, key, _, value) { el[key] = value },
    setElementText(el, value) { el.text = value },
    insert(el, parent, anchor) {
      el.parent = parent
      parent.children.splice(anchor ? parent.children.indexOf(anchor) : parent.children.length, 0, el)
    },
    remove(el) { el.parent.children.splice(el.parent.children.indexOf(el), 1) },
    parentNode: el => el.parent,
    nextSibling: el => el.parent.children[el.parent.children.indexOf(el) + 1]
  })
  const root = new Element()
  const app = renderer.createApp(() => vue.h(exports.default, {
    systems: [{ systemId: 'ALPHA', systemName: '甲' }, { systemId: 'BETA', systemName: '乙' }],
    searchable: true, disabled: false, modelValue: selected.value,
    'onUpdate:modelValue': value => { changes.push(value); selected.value = value }
  }))
  app.mount(root)
  t.after(() => app.unmount())
  const field = root.children.find(el => el.class === 'system-field').children[0]
  const menu = () => root.children.find(el => el.class === 'system-menu')
  const options = () => menu().children[0].children.filter(el => el.role === 'option')
  return { field, menu, options, changes, active: () => active }
}

for (const action of ['Escape', '选择系统']) {
  test(action + ' 后焦点回到输入框不重弹，继续输入时从第一个字开始筛选', async t => {
    const { field, menu, options, changes, active } = mount(t)
    field.focus()
    await vue.nextTick()
    field.type('乙')
    await vue.nextTick()
    assert.equal(options().length, 1)
    menu().focus()
    assert.equal(active(), menu())
    if (action === 'Escape') {
      const event = new Event('keydown', { cancelable: true })
      menu().onKeydown(Object.assign(event, { key: 'Escape' }))
      assert.equal(event.defaultPrevented, true)
      assert.equal(event.cancelBubble, true)
    } else {
      options()[0].onClick()
    }
    await vue.nextTick()
    assert.equal(active(), field)
    assert.equal(menu(), undefined)
    assert.equal(field['aria-expanded'], false)
    assert.equal(field.value, action === 'Escape' ? 'ALPHA' : 'BETA')
    assert.equal(field.selection, field.value)
    assert.deepEqual(changes, action === 'Escape' ? [] : ['BETA'])

    field.type('aL')
    await vue.nextTick()
    assert.equal(field['aria-expanded'], true)
    assert.equal(field.value, 'aL')
    assert.equal(options().length, 1)
    assert.equal(options()[0].children[1].text, 'ALPHA')
    field.onKeydown({ key: 'Enter', preventDefault() {} })
    await vue.nextTick()
    assert.equal(menu(), undefined)
    assert.equal(field.value, 'ALPHA')
    assert.deepEqual(changes, action === 'Escape' ? ['ALPHA'] : ['BETA', 'ALPHA'])
  })
}
