import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// 编译真实弹窗模板、写作参数组装及关联筛选，在内存中检查交互，不生成或发布内容。
function load(path, modules, inlineTemplate = false) {
  const source = readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
  const code = path.endsWith('.vue')
    ? compileScript(parse(source).descriptor, { id: path, inlineTemplate }).content
    : source
  const { outputText } = ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const exports = {}
  runInNewContext(outputText, { exports, require: key => modules[key] ?? {} })
  return exports
}

const writing = load('components/AiWritingPanel.vue', {
  vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
  'vue-router': { useRouter: () => ({}) },
  '@/stores/app': { useAppStore: () => ({ state: {} }) },
  '@/utils/modelPreferences': { useModelPreferences: () => ({ effectiveModelId: () => 'local' }) }
}).default
const drafts = load('utils/personalDrafts.ts', { vue })
const doc = { title: '演示', sections: [{ label: '步骤', text: '核对结果' }] }
const note = (id, project_id) => ({
  id, project_id, title: '经验' + id, category: 'other', tags: ['演示'],
  event_ids: [id], remediation_ids: [100 + id], jira_keys: ['TEST-' + id]
})
const projects = [{ id: 2, name: '乙' }, { id: 3, name: '丙' }]

function mount(t, options, preview = doc) {
  const saved = []
  const brought = []
  const props = vue.reactive({ ...options, personal: { savePreview: (_, id) => saved.push(id) } })
  const ui = { saved, brought, props, verify: async () => true, messages: [], cleared: false }
  const AppModal = {
    inheritAttrs: false,
    setup(_, { slots }) { return () => slots.default().find(node => node.props?.scene === 'knowledge') }
  }
  const Panel = {
    props: writing.props,
    setup(props, ctx) {
      const model = writing.setup(props, ctx)
      return () => {
        ui.payload = model.buildBasePayload()
        const actions = ctx.slots['draft-actions']({
          doc: preview, busy: false, verify: ui.verify, done() { ui.cleared = true }
        })
        ui.save = actions[0].props.onClick
        ui.picker = actions.find(node => node.type === 'select')?.props
        ui.bring = actions.find(node => node.props?.class?.includes('btn-primary'))?.props
        return null
      }
    }
  }
  const modal = load('components/NoteExtractionModal.vue', {
    vue, '@/utils/personalDrafts': drafts, './AppModal.vue': { default: AppModal },
    '@/stores/app': { useAppStore: () => ({ toast: message => ui.messages.push(message) }) },
    './AiWritingPanel.vue': { default: Panel }
  }, true).default
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => ({}), nextSibling: () => null
  })
  const app = renderer.createApp(() => vue.h(modal, {
    ...props, onBring(text, done) { brought.push(text); done() }
  }))
  app.mount({})
  t.after(() => app.unmount())
  return ui
}

test('跨项目只按经验 ID 取数，显式选目标后仅保留目标项目关联，私稿无预设项目', async t => {
  const ui = mount(t, { notes: [note(11, 1), note(22, 2)], publishableProjects: projects })
  assert.deepEqual(Array.from(ui.payload.note_ids), [11, 22])
  assert.equal('project_id' in ui.payload, false)
  assert.equal('note_id' in ui.payload, false)
  assert.ok(ui.bring.disabled)
  await ui.bring.onClick()
  assert.equal(ui.brought.length, 0)
  ui.picker['onUpdate:modelValue'](2)
  await vue.nextTick()
  assert.equal(ui.bring.disabled, false)
  assert.equal('project_id' in ui.payload, false)
  ui.save()
  assert.deepEqual(ui.saved, [null])
  await ui.bring.onClick()
  const [draft] = ui.brought
  assert.equal(draft.project_id, 2)
  assert.deepEqual(Array.from(draft.event_ids), [22])
  assert.deepEqual(Array.from(draft.remediation_ids), [122])
  assert.deepEqual(Array.from(draft.jira_keys), ['TEST-22'])
})

test('跨项目 SOP 正文含章节标题超限时保留预览，精简至 10000 字后可直接带入', async t => {
  const section = { label: '步骤', text: '甲'.repeat(10001 - '## 步骤\n'.length) }
  const preview = { title: '演示', sections: [section] }
  const ui = mount(t, { notes: [note(11, 1), note(22, 2)], publishableProjects: projects }, preview)
  ui.picker['onUpdate:modelValue'](2)
  await vue.nextTick()
  await ui.bring.onClick()
  assert.equal(ui.brought.length, 0)
  assert.equal(ui.cleared, false)
  assert.match(ui.messages[0], /正文超过 10,000 字.*原稿已保留/)
  assert.equal(section.text.length, 10001 - '## 步骤\n'.length)
  section.text = section.text.slice(1)
  await ui.bring.onClick()
  assert.equal(ui.brought[0].content.length, 10000)
  assert.equal(ui.brought[0].project_id, 2)
  assert.equal(ui.cleared, true)
})

test('校验期间切换目标时取消原带入，另选项目时不继承其他项目关联', async t => {
  const ui = mount(t, { notes: [note(11, 1), note(22, 2)], publishableProjects: projects })
  ui.picker['onUpdate:modelValue'](2)
  await vue.nextTick()
  const pending = ui.bring.onClick()
  ui.picker['onUpdate:modelValue'](3)
  await pending
  assert.equal(ui.brought.length, 0)
  await ui.bring.onClick()
  assert.equal(ui.brought[0].project_id, 3)
  assert.equal(ui.brought[0].event_ids, undefined)
  assert.equal(ui.brought[0].remediation_ids, undefined)
  assert.equal(ui.brought[0].jira_keys, undefined)
})

test('无权限不提供带入入口，权限撤销后不能沿用已选项目', async t => {
  const ui = mount(t, { notes: [note(11, 1), note(22, 2)], publishableProjects: projects })
  ui.picker['onUpdate:modelValue'](2)
  await vue.nextTick()
  const bring = ui.bring.onClick
  ui.props.publishableProjects = []
  await vue.nextTick()
  assert.equal(ui.picker, undefined)
  assert.equal(ui.bring, undefined)
  await bring()
  assert.equal(ui.brought.length, 0)
  ui.save()
  assert.deepEqual(ui.saved, [null])
})

test('单条及同项目多条保留取数范围、私稿归属和原有带入权限', async t => {
  const single = mount(t, { note: note(22, 2), canBring: false })
  assert.equal(single.payload.note_id, 22)
  assert.equal(single.payload.project_id, 2)
  assert.equal('note_ids' in single.payload, false)
  assert.equal(single.bring, undefined)
  const same = mount(t, { notes: [note(22, 2), note(25, 2)], publishableProjects: projects })
  assert.equal(same.payload.project_id, 2)
  assert.deepEqual(Array.from(same.payload.note_ids), [22, 25])
  assert.equal(same.picker, undefined)
  same.save()
  assert.deepEqual(same.saved, [2])
  await same.bring.onClick()
  assert.deepEqual(Array.from(same.brought[0].event_ids), [22, 25])
})
