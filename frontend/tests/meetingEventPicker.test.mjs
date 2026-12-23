import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import ts from 'typescript'
import * as pagination from '../src/composables/useClientPagination.ts'
import * as format from '../src/utils/format.ts'
import * as meetingAgenda from '../src/utils/meetingAgenda.ts'

function compile(relPath, id) {
  const source = readFileSync(new URL(relPath, import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id })
  return ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
}

const pickerCode = compile('../src/views/meetings/MeetingEventPickerModal.vue', 'meeting-event-picker')
const previewCode = compile('../src/views/meetings/MeetingPreviewTab.vue', 'meeting-preview-tab')
const createCode = compile('../src/views/meetings/MeetingCreateView.vue', 'meeting-create-view')

function flush() {
  return new Promise((resolve) => setImmediate(resolve))
}

function mountPicker(t, opts = {}) {
  const emitted = []
  const props = vue.reactive({
    open: opts.open ?? false,
    projectId: opts.projectId ?? null,
    projectName: opts.projectName ?? '事件专项',
    selectedEventIds: opts.selectedEventIds ?? [],
    selectionInvalid: opts.selectionInvalid ?? false,
    saving: opts.saving ?? false,
    confirmLabel: opts.confirmLabel ?? '保存事件选择'
  })
  const api = {
    listProjectRemediations: opts.listProjectRemediations || (async () => [])
  }
  const modules = {
    vue,
    '@/api/client': { api }
  }
  const exports = {}
  runInNewContext(pickerCode, { exports, require: (id) => (id.endsWith('.vue') ? {} : modules[id] ?? {}) })

  let vm
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      vm = exports.default.setup(props, {
        expose() {},
        emit(name, ...args) {
          emitted.push({ name, args })
        }
      })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  return { vm, props, emitted }
}

test('MeetingEventPickerModal：每次打开拉取最新列表、去重并丢弃过期慢请求响应', async (t) => {
  let resolveProj10
  const calls = []
  const { vm, props } = mountPicker(t, {
    listProjectRemediations: (pid) => {
      calls.push(pid)
      if (pid === 10) {
        return new Promise((resolve) => {
          resolveProj10 = resolve
        })
      }
      return Promise.resolve([
        { id: 201, title: '项目20事件A', done: 0, total: 1 },
        { id: 202, title: '项目20事件B', done: 1, total: 1 }
      ])
    }
  })

  // 打开项目 10（慢请求未返回），迅速切到项目 20（含重复 ID）
  props.projectId = 10
  props.selectedEventIds = [101]
  props.open = true
  await flush()

  props.projectId = 20
  props.selectedEventIds = [201, 201, 202]
  await flush()

  assert.deepEqual(calls, [10, 20])
  assert.deepEqual(Array.from(vm.draft.value), [201, 202])

  // 项目 10 迟到返回，绝不能覆盖项目 20 的列表与勾选
  resolveProj10([{ id: 101, title: '项目10旧事件', done: 0, total: 1 }])
  await flush()

  assert.deepEqual(Array.from(vm.items.value, (e) => e.id), [201, 202])
  assert.deepEqual(Array.from(vm.draft.value), [201, 202])
})

test('MeetingEventPickerModal：原选择全部失效时不悄悄切换自动全量，必须重选或显式恢复自动', async (t) => {
  const { vm, props, emitted } = mountPicker(t, {
    listProjectRemediations: async () => [
      { id: 301, title: '存活事件1', done: 0, total: 2 },
      { id: 302, title: '存活事件2', done: 1, total: 1 }
    ]
  })

  // 1) 原选 [999] 已全部删除
  props.projectId = 30
  props.selectedEventIds = [999]
  props.open = true
  await flush()

  assert.equal(vm.allOriginallyInvalid.value, true)
  assert.deepEqual(Array.from(vm.droppedIds.value), [999])
  assert.equal(vm.draft.value.length, 0)
  assert.equal(vm.isConfirmDisabled.value, true)
  assert.equal(
    emitted.some((e) => e.name === 'invalidated' && e.args[0].allInvalid === true),
    true
  )

  // 直接点主提交按钮不会发出任何 confirm
  vm.submitSelection()
  assert.equal(emitted.filter((e) => e.name === 'confirm').length, 0)

  // 显式点击「恢复按周期自动拉取」才会发出 explicitAuto=true, eventIds=[]
  vm.restoreAutoPull()
  const restores = emitted.filter((e) => e.name === 'confirm')
  assert.equal(restores.length, 1)
  assert.deepEqual(JSON.parse(JSON.stringify(restores[0].args[0])), {
    projectId: 30,
    eventIds: [],
    explicitAuto: true
  })

  // 2) 重开且后端标记 selectionInvalid=true 时，同样拦截空确认；勾选存活事件后允许提交
  props.open = false
  await flush()
  emitted.length = 0
  props.selectedEventIds = []
  props.selectionInvalid = true
  props.open = true
  await flush()

  assert.equal(vm.allOriginallyInvalid.value, true)
  assert.equal(vm.isConfirmDisabled.value, true)
  vm.toggleDraft(302)
  assert.equal(vm.isConfirmDisabled.value, false)
  vm.submitSelection()
  const confirms = emitted.filter((e) => e.name === 'confirm')
  assert.equal(confirms.length, 1)
  assert.deepEqual(JSON.parse(JSON.stringify(confirms[0].args[0])), {
    projectId: 30,
    eventIds: [302],
    explicitAuto: false
  })
})

test('MeetingPreviewTab：其他议程操作省略失效项 event_ids 保留失效意图，恢复自动时显式传 event_ids: []', async (t) => {
  const emitted = []
  const props = vue.reactive({
    meeting: {
      id: 9,
      status: 'draft',
      version: 2,
      excluded_ids: [],
      projects: [
        {
          id: 10,
          name: '失效事件项目',
          group_kind: 'events',
          minutes: 10,
          selected_event_ids: [],
          event_selection_invalid: true,
          meeting_events: [],
          todos: [],
          report: {}
        },
        {
          id: 20,
          name: '正常事件项目',
          group_kind: 'events',
          minutes: 5,
          selected_event_ids: [201],
          meeting_events: [{ id: 201, title: '事件201', tasks: [] }],
          todos: [],
          report: {}
        }
      ]
    },
    allProjects: [],
    savingAgenda: false
  })
  const store = {
    state: { user: { id: 'host' }, groups: [], people: [] },
    canControlMeeting: () => true,
    groupName: () => '事件维护',
    personName: (id) => id
  }
  const modules = {
    vue,
    'vue-router': { useRoute: () => ({ query: {} }) },
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useClientPagination': pagination,
    '@/router/navigation': { parsePositiveIntQuery: () => null, restoredPageSize: (_, opts) => opts[0] },
    '@/utils/meetingAgenda': meetingAgenda,
    '@/utils/format': format
  }
  const exports = {}
  runInNewContext(previewCode, {
    exports,
    require: (id) => (id.endsWith('.vue') ? {} : modules[id] ?? {})
  })

  let vm
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      vm = exports.default.setup(props, {
        expose() {},
        emit(name, ...args) {
          emitted.push({ name, args })
        }
      })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await flush()

  // 1) 调整项目 20 时长时，项目 10 省略 event_ids（不发 event_ids: []），保留失效意图
  vm.changeMinutes(20, 15)
  assert.equal(emitted.length, 1)
  const items1 = emitted[0].args[0].items
  const item10AfterOtherOp = items1.find((it) => it.project_id === 10)
  const item20AfterOtherOp = items1.find((it) => it.project_id === 20)
  assert.equal('event_ids' in item10AfterOtherOp, false)
  assert.deepEqual(Array.from(item20AfterOtherOp.event_ids), [201])

  // 2) 用户在选择器中主动确认恢复按周期自动拉取，必须显式传 event_ids: []
  vm.onConfirmDraftEventSelection({ projectId: 10, eventIds: [], explicitAuto: true })
  assert.equal(emitted.length, 2)
  const items2 = emitted[1].args[0].items
  const item10AfterRestore = items2.find((it) => it.project_id === 10)
  assert.equal('event_ids' in item10AfterRestore, true)
  assert.deepEqual(Array.from(item10AfterRestore.event_ids), [])
})

test('议程实际请求区分不改变指定事件、恢复自动和指定事件', async () => {
  const source = readFileSync(new URL('../src/api/client.ts', import.meta.url), 'utf8')
  const client = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
  const exports = {}
  const modules = {
    './listReads': { clearListReads() {} },
    '@/utils/basePath': { withAppBase: path => path, csrfCookieName: () => 'stub' }
  }
  const requests = []
  runInNewContext(client, {
    exports, require: id => modules[id], FormData, URLSearchParams,
    async fetch(url, options) {
      if (options.body) requests.push({ url, body: JSON.parse(options.body) })
      return { ok: true, status: 200, text: async () => '{}' }
    }
  })
  const agenda = { items: [
    { project_id: 10, minutes: 10 },
    { project_id: 20, minutes: 15, event_ids: [] },
    { project_id: 30, minutes: 20, event_ids: [302] }
  ], excluded_ids: [] }
  await exports.api.updateAgenda(1, { version: 5, ...agenda })
  assert.deepEqual(requests[0], { url: '/api/meetings/1/agenda', body: { version: 5, ...agenda } })
  await exports.api.createMeeting({ initial_agenda: agenda })
  assert.deepEqual(requests[1].body.initial_agenda, agenda)
})

test('MeetingCreateView：检测到指定事件全部失效时阻断静默创建，移出或显式恢复后才放行', async (t) => {
  const toasts = []
  let createCalls = 0
  let createPayload
  let updates = 0
  const store = {
    state: {
      user: { id: 'host' },
      groups: [{ id: 1, name: '事件组', kind: 'events', active: true, order: 1 }],
      people: [{ id: 'host', name: '主持人', role: 'sre', active: true }]
    },
    canCreateMeeting: vue.computed(() => true),
    selectableActivePeople: vue.computed(() => [{ id: 'host', name: '主持人', role: 'sre', active: true }]),
    isPickerHiddenPerson: () => false,
    groupName: () => '事件组',
    personName: (id) => id,
    toast(msg, type) {
      toasts.push({ msg, type })
    },
    onLiveSync: () => () => {},
    emitLiveSync() {},
    notifyError(err) {
      throw err
    }
  }
  const api = {
    previewMeeting: async () => ({
      projects: [
        {
          id: 10,
          name: '核心事件项目',
          group_id: 1,
          group_kind: 'events',
          reporter: 'host',
          minutes: 5,
          stats: { total: 0, open: 0, done: 0, overdue: 0, blocked: 0 },
          meeting_events: [],
          report: {}
        }
      ]
    }),
    listProjects: async () => [],
    listSummaries: async () => [],
    createMeeting: async (payload) => {
      createCalls += 1
      createPayload = payload
      return { id: 88, version: 0, initial_agenda_saved: Boolean(payload.initial_agenda) }
    },
    updateAgenda: async () => { updates++; return { id: 88, version: 1 } }
  }
  const modules = {
    vue,
    'vue-router': { RouterLink: {}, useRouter: () => ({ push: async () => {} }) },
    '@/api/client': { api },
    '@/stores/app': { useAppStore: () => store },
    '@/composables/useClientPagination': pagination,
    '@/utils/meetingAgenda': meetingAgenda,
    '@/utils/format': format
  }
  const exports = {}
  runInNewContext(createCode, {
    exports,
    require: (id) => (id.endsWith('.vue') ? {} : modules[id] ?? {}),
    setTimeout,
    clearTimeout
  })

  let vm
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({
    setup() {
      vm = exports.default.setup({}, { expose() {}, emit() {} })
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await flush()

  vm.attendees.value = ['host']
  vm.selectedEventIdsByProject[10] = [999]
  vm.onEventPickerInvalidated({ projectId: 10, droppedIds: [999], allInvalid: true })
  assert.equal(vm.invalidEventSelectionByProject[10], true)

  // 未处理失效前阻断提交
  await vm.handleSubmit()
  assert.equal(createCalls, 0)
  assert.match(toasts.at(-1)?.msg || '', /原指定的事件已失效/)

  // 显式恢复按周期自动拉取后清除失效标记并允许创建
  vm.onConfirmEventPickerSelection({ projectId: 10, eventIds: [], explicitAuto: true })
  assert.equal(vm.invalidEventSelectionByProject[10], undefined)
  assert.equal(vm.selectedEventIdsByProject[10], undefined)
  await vm.handleSubmit()
  assert.equal(createCalls, 1)
  assert.equal(createPayload.initial_agenda, undefined)
  vm.onConfirmEventPickerSelection({ projectId: 10, eventIds: [301], explicitAuto: false })
  await vm.handleSubmit()
  assert.equal(createCalls, 2)
  assert.deepEqual(Array.from(createPayload.initial_agenda.items[0].event_ids), [301])
  assert.equal(updates, 0)

  // 移出议程项目同时清理已选事件与失效标记
  vm.selectedEventIdsByProject[10] = [301]
  vm.invalidEventSelectionByProject[10] = true
  vm.excludeRow({ id: 10, name: '核心事件项目' })
  assert.equal(vm.selectedEventIdsByProject[10], undefined)
  assert.equal(vm.invalidEventSelectionByProject[10], undefined)
})
