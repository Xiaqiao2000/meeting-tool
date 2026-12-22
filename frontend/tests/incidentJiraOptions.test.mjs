import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'
import * as format from '../src/utils/format.ts'
import * as actions from '../src/utils/jiraActions.ts'

const composableSource = readFileSync(
  new URL('../src/composables/useJiraGatewayOptions.ts', import.meta.url),
  'utf8'
)
const { outputText: composableOutputText } = ts.transpileModule(composableSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

const aiModalSource = readFileSync(
  new URL('../src/views/projects/IncidentAiTasksModal.vue', import.meta.url),
  'utf8'
)
const aiModalScript = compileScript(parse(aiModalSource).descriptor, { id: 'incident-ai-tasks' })
const { outputText: aiModalOutputText } = ts.transpileModule(aiModalScript.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

const workspaceSource = readFileSync(
  new URL('../src/views/projects/IncidentReportWorkspace.vue', import.meta.url),
  'utf8'
)
const workspaceScript = compileScript(parse(workspaceSource).descriptor, { id: 'incident-workspace' })
const { outputText: workspaceOutputText } = ts.transpileModule(workspaceScript.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
})

class MockApiError extends Error {
  constructor(message, status, data) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.data = data
  }
  get reference() {
    return ''
  }
}

const SYNTH_SYSTEMS = [
  { systemId: 'PAY_CORE', systemName: '支付核心系统' },
  { systemId: 'SETTLE_V2', systemName: '清算中心' },
  { systemId: 'DUP_A', systemName: '重复测试系统' },
  { systemId: 'DUP_B', systemName: '重复测试系统' }
]

function buildStore(opts = {}) {
  const peopleList = opts.people || [
    { id: 'u_pm', name: '项目成员甲', role: 'sre', active: true },
    { id: 'u_pm2', name: '项目成员乙', role: 'member', active: true },
    { id: 'u_ext', name: '外部跟进人', role: 'member', active: true }
  ]
  const byId = new Map(peopleList.map(p => [p.id, p]))
  const toasts = []
  const store = {
    state: {
      people: peopleList,
      user: peopleList[0]
    },
    selectableActivePeople: vue.computed(() => peopleList.filter(p => p.active && p.role !== 'pending')),
    personOf: id => byId.get(id),
    personName: id => byId.get(id)?.name || id || '—',
    filterSelectableMemberIds: ids => ids,
    refreshCatalog: async () => {},
    toast(msg, type) {
      toasts.push({ msg, type })
    },
    notifyError(err, fallback) {
      toasts.push({ msg: err?.message || fallback, type: 'error' })
    }
  }
  return { store, toasts }
}

function buildModules(api, store) {
  const modules = {
    vue,
    '@/api/client': { api, ApiError: MockApiError },
    '@/stores/app': { useAppStore: () => store },
    '@/utils/format': format,
    '@/utils/jiraActions': actions
  }
  const composableExports = {}
  runInNewContext(composableOutputText, {
    exports: composableExports,
    require: id => modules[id]
  })
  modules['@/composables/useJiraGatewayOptions'] = composableExports
  return modules
}

function flush() {
  return new Promise(resolve => setImmediate(resolve))
}

function mountAiModal(t, opts = {}) {
  const { store, toasts } = buildStore(opts)
  const calls = []
  const emitted = []
  const props = vue.reactive({
    open: false,
    projectId: 10,
    eventId: 20,
    shortPlan: '短期方案',
    longPlan: '长期方案',
    defaultAssignee: 'u_pm',
    eventSystem: opts.eventSystem ?? '支付核心系统',
    detailVersion: opts.detailVersion,
    jiraGateway: opts.jiraGateway ?? true,
    jiraCreateConfigured: opts.jiraCreateConfigured
  })

  const api = {
    listJiraSystems: async () => ({
      configured: opts.systemsConfigured ?? true,
      systems: opts.systems ?? SYNTH_SYSTEMS
    }),
    listProjects: async () => opts.projects || [
      { id: 10, name: '合成项目', reporter: 'u_pm', followers: ['u_pm2'] }
    ],
    getJiraCreateOptions: async () => ({
      categories: opts.categories || ['故障整改', '容量优化'],
      default_project_key: 'YWFW',
      create_url_configured: opts.createUrlConfigured ?? true
    }),
    aiExtractIncidentTasks: async () => ({
      generated_by: 'ai',
      model_label: 'Synthetic-Model',
      tasks: opts.extractedTasks || [
        {
          plan: 'short',
          title: '核查支付线程池上限',
          assignee: 'u_pm',
          priority: 'high',
          start_date: '2026-06-01',
          due_date: '2026-06-05',
          create_jira: true
        },
        {
          plan: 'long',
          title: '补充跨机房压测演练',
          assignee: 'u_ext',
          priority: 'medium',
          start_date: '2026-06-02',
          due_date: '2026-06-20',
          create_jira: false
        }
      ]
    }),
    batchCreateIncidentTasks: opts.batchCreateIncidentTasks || (async (projectId, eventId, tasks, version) => {
      calls.push({ projectId, eventId, tasks, version })
      return opts.batchResponse || {
        created: tasks.length,
        jira_queued: tasks.filter(x => x.create_jira).length,
        jira_skipped: [],
        jira_gateway: Boolean(props.jiraGateway),
        jira_create_configured: opts.createUrlConfigured ?? true,
        detail: { version: (version ?? 0) + 1 }
      }
    })
  }

  const modules = buildModules(api, store)
  const exports = {}
  runInNewContext(aiModalOutputText, {
    exports,
    require: id => (id.endsWith('.vue') ? {} : modules[id])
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

  const open = async (patch = {}) => {
    Object.assign(props, patch, { open: true })
    await flush()
  }
  return { vm, props, calls, toasts, emitted, open }
}

function makeDetail(overrides = {}) {
  return {
    event: {
      id: 20,
      project_id: 10,
      title: '合成故障事件',
      description: '模拟现象',
      detail_url: '',
      recorder: 'u_pm',
      recorder_name: '项目成员甲',
      updated_at: '2026-06-01T10:00:00Z',
      version: 0,
      system: '支付核心系统',
      ...(overrides.event || {})
    },
    version: overrides.version ?? 0,
    owner: 'u_pm',
    owner_name: '项目成员甲',
    short_plan: '',
    long_plan: '',
    can_manage: true,
    jira_gateway: overrides.jira_gateway ?? true,
    jira_create_configured: overrides.jira_create_configured,
    report_stage: 'draft',
    report_data: {
      scenario: '模拟场景',
      conclusion: '模拟根因',
      handling: '模拟处置',
      short_plan: '',
      long_plan: '',
      short_plan_items: overrides.short_plan_items || [
        {
          title: '调整连接池阈值',
          assignee: 'u_pm',
          start_date: '2026-06-01',
          end_date: '2026-06-03',
          priority: 'high',
          jira_key: ''
        }
      ],
      long_plan_items: overrides.long_plan_items || [],
      impact_scope: '',
      timeline: [],
      analysis_path: ''
    },
    projects: [],
    tasks: []
  }
}

function mountWorkspace(t, opts = {}) {
  const { store, toasts } = buildStore(opts)
  const calls = []
  const emitted = []
  const props = vue.reactive({
    projectId: 10,
    detail: makeDetail(opts.detail),
    totalTasks: 0,
    doneTasks: 0
  })

  const api = {
    listJiraSystems: async () => ({
      configured: opts.systemsConfigured ?? true,
      systems: opts.systems ?? SYNTH_SYSTEMS
    }),
    listProjects: async () => opts.projects || [
      { id: 10, name: '合成项目', reporter: 'u_pm', followers: ['u_pm2'] }
    ],
    getJiraCreateOptions: async () => ({
      categories: opts.categories || ['故障整改', '容量优化'],
      default_project_key: 'YWFW',
      create_url_configured: opts.createUrlConfigured ?? true
    }),
    createIncidentPlanItemTask: opts.createIncidentPlanItemTask || (async (projectId, eventId, payload) => {
      calls.push({ projectId, eventId, payload })
      if (opts.planResponse) return opts.planResponse(payload)
      return {
        task: {
          id: 901,
          title: payload.item.title,
          assignee: payload.item.assignee,
          assignee_name: store.personName(payload.item.assignee),
          jira_key: payload.item.jira_key || null,
          sync_state: payload.item.jira_key ? 'synced' : payload.create_jira ? 'queued' : 'unlinked',
          jira_status: ''
        },
        jira_queued: Boolean(payload.create_jira && !payload.item.jira_key),
        jira_bound: Boolean(payload.item.jira_key),
        jira_skipped_reason: '',
        jira_gateway: Boolean(props.detail.jira_gateway),
        jira_create_configured: opts.createUrlConfigured ?? true,
        detail: { ...props.detail, version: (props.detail.version ?? 0) + 1 }
      }
    }),
    incidentReportExportUrl: () => '/mock-export',
    ...opts.reportApi
  }

  const modules = buildModules(api, store)
  const exports = {}
  runInNewContext(workspaceOutputText, {
    exports,
    require: id => (id.endsWith('.vue') ? {} : modules[id])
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

  return { vm, props, calls, toasts, emitted }
}

// ==================== 1. 纯函数测试 ====================

test('resolveEventJiraSystem：覆盖 ID / 名称 / 组合名 / 歧义 / 缺失 / 目录异常，绝不回填 YWFW', () => {
  const byId = actions.resolveEventJiraSystem('pay_core', SYNTH_SYSTEMS, 'ready')
  assert.equal(byId.status, 'matched')
  assert.equal(byId.matchedId, 'PAY_CORE')
  assert.equal(byId.matchedBy, 'id')

  const byName = actions.resolveEventJiraSystem('  清算中心 ', SYNTH_SYSTEMS, 'ready')
  assert.equal(byName.status, 'matched')
  assert.equal(byName.matchedId, 'SETTLE_V2')
  assert.equal(byName.matchedBy, 'name')

  const byComposite = actions.resolveEventJiraSystem('支付核心系统(PAY_CORE)', SYNTH_SYSTEMS, 'ready')
  assert.equal(byComposite.status, 'matched')
  assert.equal(byComposite.matchedId, 'PAY_CORE')
  assert.equal(byComposite.matchedBy, 'composite')

  const ambiguous = actions.resolveEventJiraSystem('重复测试系统', SYNTH_SYSTEMS, 'ready')
  assert.equal(ambiguous.status, 'ambiguous')
  assert.equal(ambiguous.matchedId, '')
  assert.notEqual(ambiguous.matchedId, 'YWFW')

  const missing = actions.resolveEventJiraSystem('   ', SYNTH_SYSTEMS, 'ready')
  assert.equal(missing.status, 'missing')
  assert.equal(missing.matchedId, '')

  const unmatched = actions.resolveEventJiraSystem('不存在的业务系统', SYNTH_SYSTEMS, 'ready')
  assert.equal(unmatched.status, 'unmatched')
  assert.equal(unmatched.matchedId, '')

  const loading = actions.resolveEventJiraSystem('PAY_CORE', [], 'loading')
  assert.equal(loading.status, 'loading')
  assert.equal(loading.matchedId, '')

  const errRawId = actions.resolveEventJiraSystem('PAY_CORE', [], 'error')
  assert.equal(errRawId.status, 'matched')
  assert.equal(errRawId.matchedId, 'PAY_CORE')
  assert.equal(errRawId.matchedBy, 'raw_id')

  const errChineseName = actions.resolveEventJiraSystem('支付核心系统', [], 'error')
  assert.equal(errChineseName.status, 'unmatched')
  assert.equal(errChineseName.matchedId, '')
})

test('validateJiraGatewayRow：事件与普通待办均支持默认回落 defaultProjectKey（YWFW），同时支持显式覆盖', () => {
  const eventDefaultSys = actions.validateJiraGatewayRow({
    title: '事件整改任务',
    isEvent: true,
    defaultProjectKey: 'YWFW',
    categories: ['脚本开发', '故障整改'],
    allowedMembers: ['u_pm'],
    draft: {
      project_key: '',
      category: '脚本开发',
      assignee: 'u_pm',
      estimate_hours: '',
      start_date: '2026-06-01',
      end_date: '2026-06-05'
    },
    includeDatesInOptions: true
  })
  assert.equal(eventDefaultSys.ok, true)
  assert.equal(eventDefaultSys.option?.project_key, 'YWFW')
  assert.equal(eventDefaultSys.option?.category, '脚本开发')

  const eventValid = actions.validateJiraGatewayRow({
    title: '事件整改任务',
    isEvent: true,
    defaultProjectKey: 'YWFW',
    categories: ['脚本开发', '故障整改'],
    allowedMembers: ['u_pm'],
    draft: {
      project_key: 'pay_core',
      category: '故障整改',
      assignee: 'u_pm',
      estimate_hours: '3.5',
      start_date: '2026-06-01',
      end_date: '2026-06-05'
    },
    includeDatesInOptions: true
  })
  assert.equal(eventValid.ok, true)
  assert.deepEqual(eventValid.option, {
    project_key: 'PAY_CORE',
    assignee: 'u_pm',
    category: '故障整改',
    estimate_hours: '3.5',
    start_date: '2026-06-01',
    end_date: '2026-06-05'
  })

  const ordinaryFallback = actions.validateJiraGatewayRow({
    title: '普通日常待办',
    isEvent: false,
    defaultProjectKey: 'YWFW',
    categories: ['故障整改'],
    allowedMembers: ['u_pm'],
    existingStartDate: '2026-06-01',
    existingEndDate: '2026-06-02',
    draft: {
      project_key: '',
      category: '故障整改',
      assignee: 'u_pm',
      estimate_hours: ''
    }
  })
  assert.equal(ordinaryFallback.ok, true)
  assert.equal(ordinaryFallback.option?.project_key, 'YWFW')
})

// ==================== 2. IncidentAiTasksModal.vue 测试 ====================

test('IncidentAiTasksModal：网关模式默认系统 YWFW 与脚本开发，携带顶层 version=0 与逐行 jira_options，支持显式修改', async t => {
  const { vm, calls, toasts, open } = mountAiModal(t, {
    eventSystem: '支付核心系统',
    detailVersion: 0,
    jiraGateway: true
  })
  await open()

  // 行 1：默认系统 ID 为 YWFW；跟进人 u_pm 已在项目在用成员内，无需补选
  const row1 = vm.rows.value[0]
  const row2 = vm.rows.value[1]
  assert.equal(row1.jira_project_key, 'YWFW')
  assert.equal(vm.rowNeedsJiraAssigneePicker(row1), false)

  // 可手动覆盖系统 ID 与分类
  vm.onRowProjectKeyChange(row1, 'PAY_CORE')
  vm.batchCategory.value = '故障整改'
  vm.applyBatchDefaults()
  assert.equal(row1.jira_category, '故障整改')
  // row2 未勾选 create_jira，不带 jira_options
  assert.equal(row2.create_jira, false)

  // 开启 row2 同时转 Jira 时，因 u_ext 不在项目成员中，必须提示补选 Jira 经办人
  row2.create_jira = true
  assert.equal(vm.rowNeedsJiraAssigneePicker(row2), true)
  row2.jira_category = '容量优化'
  await vm.submitBatch()
  assert.equal(calls.length, 0)
  assert.ok(vm.rowErrors.value[row2._key]?.assignee)

  // 取消 row2 同时转 Jira 后，仅 row1 带 jira_options，顶层 version 必须为 0（而非省略）
  row2.create_jira = false
  row1.jira_estimate_hours = '4'
  await vm.submitBatch()
  assert.equal(calls.length, 1)
  assert.strictEqual(calls[0].version, 0)
  assert.equal(calls[0].tasks.length, 2)
  assert.deepEqual(calls[0].tasks[0].jira_options, {
    project_key: 'PAY_CORE',
    assignee: 'u_pm',
    category: '故障整改',
    estimate_hours: '4',
    start_date: '2026-06-01',
    end_date: '2026-06-05'
  })
  assert.equal('jira_options' in calls[0].tasks[1], false)
  assert.equal(toasts[0]?.type, 'success')
})

test('IncidentAiTasksModal：默认回填 YWFW 与脚本开发；缺 detailVersion 阻断网关建单；409 提示防重并触发 refresh', async t => {
  // 1) 未匹配系统默认使用 YWFW 与脚本开发并可直接提交
  const m1 = mountAiModal(t, {
    eventSystem: '未知外部系统',
    detailVersion: 2,
    jiraGateway: true,
    categories: ['脚本开发', '故障整改']
  })
  await m1.open()
  assert.equal(m1.vm.rows.value[0].jira_project_key, 'YWFW')
  assert.equal(m1.vm.rows.value[0].jira_category, '脚本开发')
  await m1.vm.submitBatch()
  assert.equal(m1.calls.length, 1)
  assert.equal(m1.calls[0].tasks[0].jira_options.project_key, 'YWFW')
  assert.equal(m1.calls[0].tasks[0].jira_options.category, '脚本开发')

  // 2) 网关建单缺少有效 detailVersion 时阻断提交
  const m2 = mountAiModal(t, {
    eventSystem: 'PAY_CORE',
    detailVersion: undefined,
    jiraGateway: true
  })
  await m2.open()
  m2.vm.rows.value[0].jira_category = '故障整改'
  await m2.vm.submitBatch()
  assert.equal(m2.calls.length, 0)
  assert.match(m2.vm.errorMsg.value, /版本号缺失/)

  // 3) 409 冲突提示防重并 emit('refresh')，不误报成功
  const m3 = mountAiModal(t, {
    eventSystem: 'PAY_CORE',
    detailVersion: 3,
    jiraGateway: true,
    batchCreateIncidentTasks: async () => {
      throw new MockApiError('事件版本冲突', 409)
    }
  })
  await m3.open()
  m3.vm.rows.value[0].jira_category = '故障整改'
  await m3.vm.submitBatch()
  assert.match(m3.vm.errorMsg.value, /刷新.*避免重复建单/)
  assert.equal(m3.emitted.some(e => e.name === 'refresh'), true)
  assert.equal(m3.emitted.some(e => e.name === 'created'), false)
  assert.equal(m3.toasts.some(x => x.type === 'success'), false)
})

test('IncidentAiTasksModal：直连模式不变；未配置建单时禁用转 Jira 且不误报成功', async t => {
  // 1) 直连模式正常提交，不带 jira_options，顶层带 version
  const m1 = mountAiModal(t, {
    jiraGateway: false,
    detailVersion: 5,
    jiraCreateConfigured: true
  })
  await m1.open()
  await m1.vm.submitBatch()
  assert.equal(m1.calls.length, 1)
  assert.strictEqual(m1.calls[0].version, 5)
  assert.equal('jira_options' in m1.calls[0].tasks[0], false)
  assert.equal(m1.calls[0].tasks[0].create_jira, true)

  // 2) 直连模式未配置建单：默认取消勾选并给出明确文案，提交时 create_jira=false 且不误报成功
  const m2 = mountAiModal(t, {
    jiraGateway: false,
    detailVersion: 1,
    jiraCreateConfigured: false,
    batchResponse: {
      created: 2,
      jira_queued: 0,
      jira_skipped: [],
      jira_gateway: false,
      jira_create_configured: false,
      detail: { version: 2 }
    }
  })
  await m2.open()
  assert.equal(m2.vm.jiraCreateAllowed.value, false)
  assert.match(m2.vm.jiraUnconfiguredBanner.value, /尚未配置/)
  assert.equal(m2.vm.rows.value.every(r => r.create_jira === false), true)
  await m2.vm.submitBatch()
  assert.equal(m2.calls.length, 1)
  assert.equal(m2.calls[0].tasks.every(x => x.create_jira === false), true)
  assert.equal(m2.toasts[0]?.type, 'info')
  assert.match(m2.toasts[0]?.msg, /尚未配置/)

  // 3) 后端返回 jira_queued=0 且有 jira_skipped 时绝不误报 success
  const m3 = mountAiModal(t, {
    jiraGateway: false,
    detailVersion: 1,
    jiraCreateConfigured: true,
    batchResponse: {
      created: 1,
      jira_queued: 0,
      jira_skipped: [{ task_id: 1, title: '任务1', reason: 'Jira 未开启' }],
      jira_gateway: false,
      jira_create_configured: true,
      detail: { version: 2 }
    }
  })
  await m3.open()
  await m3.vm.submitBatch()
  assert.equal(m3.toasts[0]?.type, 'info')
  assert.match(m3.toasts[0]?.msg, /未发起 Jira 建单/)
})

test('IncidentAiTasksModal：行内标签单行不折字且日期触发器使用明确宽度防挤压', () => {
  assert.match(aiModalSource, /\.ai-field-inline\s*>\s*span\s*\{[^}]*white-space:\s*nowrap;[^}]*flex-shrink:\s*0;/s)
  assert.match(aiModalSource, /\.ai-task-row-meta\s*:deep\(\.ai-date-input\)\s*\{[^}]*width:\s*132px;/s)
})

// ==================== 3. IncidentReportWorkspace.vue 测试 ====================

test('IncidentReportWorkspace：向 IncidentAiTasksModal 透传事件系统、版本、网关与配置状态及 refresh', () => {
  assert.match(workspaceSource, /:event-system="detail\.event\.system"/)
  assert.match(workspaceSource, /:detail-version="detail\.version"/)
  assert.match(workspaceSource, /:jira-gateway="detail\.jira_gateway"/)
  assert.match(workspaceSource, /:jira-create-configured="detail\.jira_create_configured"/)
  assert.match(workspaceSource, /@refresh="emit\('refresh'\)"/)
})

test('IncidentReportWorkspace：网关模式单项建单顶层携带 jira_options 与 version=0，必要时补选经办人', async t => {
  const { vm, calls, toasts } = mountWorkspace(t, {
    detail: {
      version: 0,
      jira_gateway: true,
      jira_create_configured: true,
      event: { system: '支付核心系统' },
      short_plan_items: [
        {
          title: '调整连接池阈值',
          assignee: 'u_pm',
          start_date: '2026-06-01',
          end_date: '2026-06-03',
          priority: 'high',
          jira_key: ''
        },
        {
          title: '跨团队联调',
          assignee: 'u_ext',
          start_date: '2026-06-02',
          end_date: '2026-06-06',
          priority: 'medium',
          jira_key: ''
        }
      ]
    }
  })

  // 第一项：u_pm 在项目成员中，沿用无需补选；默认系统 YWFW，可手动改为 PAY_CORE
  await vm.handleConfirmPlanItem('short', 0)
  await flush()
  assert.equal(vm.planJiraModal.open, true)
  assert.equal(vm.planJiraModal.project_key, 'YWFW')
  assert.equal(vm.planJiraNeedsAssigneePicker.value, false)

  vm.onPlanJiraProjectKeyChange('PAY_CORE')
  vm.planJiraModal.category = '故障整改'
  vm.planJiraModal.estimate_hours = '2.5'
  await vm.confirmPlanJiraWithGateway()
  assert.equal(calls.length, 1)
  assert.strictEqual(calls[0].payload.version, 0)
  assert.equal(calls[0].payload.create_jira, true)
  assert.deepEqual(calls[0].payload.jira_options, {
    project_key: 'PAY_CORE',
    assignee: 'u_pm',
    category: '故障整改',
    estimate_hours: '2.5',
    start_date: '2026-06-01',
    end_date: '2026-06-03'
  })
  assert.equal(vm.planJiraModal.open, false)
  assert.equal(toasts[0]?.type, 'success')

  // 第二项：u_ext 不在项目成员中，必须补选项目成员
  await vm.handleConfirmPlanItem('short', 1)
  await flush()
  assert.equal(vm.planJiraNeedsAssigneePicker.value, true)
  vm.planJiraModal.category = '容量优化'
  await vm.confirmPlanJiraWithGateway()
  assert.equal(calls.length, 1)
  assert.ok(vm.planJiraModal.errors.assignee)

  vm.planJiraModal.assignee = 'u_pm2'
  await vm.confirmPlanJiraWithGateway()
  assert.equal(calls.length, 2)
  assert.equal(calls[1].payload.jira_options.assignee, 'u_pm2')
  assert.equal(calls[1].payload.item.assignee, 'u_ext')
})

test('IncidentReportWorkspace：已填 jira_key 直接绑定不传 jira_options；直连模式与未配置行为准确', async t => {
  // 1) 已填 jira_key：网关模式下也直接提交绑定，不弹窗、不传 jira_options
  const w1 = mountWorkspace(t, {
    detail: {
      version: 4,
      jira_gateway: true,
      jira_create_configured: true,
      short_plan_items: [
        {
          title: '绑定已有工单',
          assignee: 'u_pm',
          start_date: '2026-06-01',
          end_date: '2026-06-02',
          priority: 'high',
          jira_key: 'OPS-888'
        }
      ]
    }
  })
  await w1.vm.handleConfirmPlanItem('short', 0)
  assert.equal(w1.vm.planJiraModal.open, false)
  assert.equal(w1.calls.length, 1)
  assert.strictEqual(w1.calls[0].payload.version, 4)
  assert.equal('jira_options' in w1.calls[0].payload, false)
  assert.equal(w1.calls[0].payload.item.jira_key, 'OPS-888')

  // 2) 直连模式未配置建单：按钮提示明确、传 create_jira=false 且提示不可发起建单（不误报 success）
  const w2 = mountWorkspace(t, {
    detail: {
      version: 2,
      jira_gateway: false,
      jira_create_configured: false
    },
    createUrlConfigured: false
  })
  assert.match(w2.vm.planItemConfirmHint(w2.vm.form.short_plan_items[0]), /尚未配置.*不可自动建单/)
  await w2.vm.handleConfirmPlanItem('short', 0)
  assert.equal(w2.calls.length, 1)
  assert.equal(w2.calls[0].payload.create_jira, false)
  assert.equal('jira_options' in w2.calls[0].payload, false)
  assert.equal(w2.toasts[0]?.type, 'info')
  assert.match(w2.toasts[0]?.msg, /Jira 建单未配置，不可发起建单/)

  // 3) 网关模式未配置建单：禁止转 Jira，允许仅生成整改待办且不误报成功
  const w3 = mountWorkspace(t, {
    detail: {
      version: 3,
      jira_gateway: true,
      jira_create_configured: false,
      event: { system: '' }
    },
    createUrlConfigured: false
  })
  await w3.vm.handleConfirmPlanItem('short', 0)
  await flush()
  assert.equal(w3.vm.planJiraModal.open, true)
  assert.equal(w3.vm.planJiraModal.project_key, 'YWFW')
  assert.equal(w3.vm.planJiraSubmitDisabled.value, true)
  await w3.vm.confirmPlanJiraWithGateway()
  assert.equal(w3.calls.length, 0)

  await w3.vm.confirmPlanJiraLocalOnly()
  assert.equal(w3.calls.length, 1)
  assert.equal(w3.calls[0].payload.create_jira, false)
  assert.equal('jira_options' in w3.calls[0].payload, false)
  assert.equal(w3.toasts.at(-1)?.type, 'info')
  assert.match(w3.toasts.at(-1)?.msg, /不可发起建单/)

  // 4) 直连模式后端返回 jira_skipped_reason / jira_queued=false 时如实提示，不误报 success
  const w4 = mountWorkspace(t, {
    detail: {
      version: 1,
      jira_gateway: false,
      jira_create_configured: true
    },
    planResponse: payload => ({
      task: { id: 902, title: payload.item.title, assignee: payload.item.assignee, sync_state: 'unlinked' },
      jira_queued: false,
      jira_bound: false,
      jira_skipped_reason: 'Jira 账号未绑定，未自动建单',
      jira_gateway: false,
      jira_create_configured: true,
      detail: makeDetail({ version: 2, jira_gateway: false })
    })
  })
  await w4.vm.handleConfirmPlanItem('short', 0)
  assert.equal(w4.toasts[0]?.type, 'info')
  assert.match(w4.toasts[0]?.msg, /未自动建单/)
})

test('批量建单冲突后刷新详情不能以新版本重放，需重新打开核对', async t => {
  const versions = []
  const { vm, props, open } = mountAiModal(t, {
    detailVersion: 0,
    batchCreateIncidentTasks: async (project, event, tasks, version) => {
      versions.push(version)
      throw new MockApiError('版本冲突', 409)
    }
  })
  await open()
  vm.rows.value[0].jira_category = '故障整改'
  await vm.submitBatch()
  await vm.submitBatch()
  props.detailVersion = 1
  await flush()
  await vm.submitBatch()
  assert.deepEqual(versions, [0])
  props.open = false
  await flush()
  await open()
  vm.rows.value[0].jira_category = '故障整改'
  await vm.submitBatch()
  assert.deepEqual(versions, [0, 1])
})

test('另一窗口更新版本后，批量与单项弹窗均不能沿用原确认内容', async t => {
  const batch = mountAiModal(t, { detailVersion: 0 })
  await batch.open()
  batch.vm.rows.value[0].jira_category = '故障整改'
  batch.props.detailVersion = 1
  await flush()
  await batch.vm.submitBatch()
  assert.equal(batch.calls.length, 0)

  const single = mountWorkspace(t)
  await single.vm.handleConfirmPlanItem('short', 0)
  await flush()
  single.vm.planJiraModal.category = '故障整改'
  single.props.detail = makeDetail({ version: 1 })
  await flush()
  await single.vm.confirmPlanJiraWithGateway()
  assert.equal(single.calls.length, 0)
})

test('单条建单先保存草稿，移除空行后按新索引和新版本提交', async t => {
  const saved = []
  const { vm, props, calls } = mountWorkspace(t, { reportApi: {
    saveIncidentReport: async (project, event, payload) => {
      saved.push(payload)
      props.detail = makeDetail({ version: payload.version + 1, short_plan_items: payload.short_plan_items })
      return props.detail
    }
  } })
  const first = vm.form.short_plan_items[0]
  vm.form.short_plan_items.push({ ...first, title: '  ' }, { ...first, title: '  新增的第二项  ' })
  vm.markDirty()
  await vm.handleConfirmPlanItem('short', 2)
  assert.equal(saved.length, 1)
  assert.equal(saved[0].short_plan_items.length, 2)
  assert.equal(vm.planJiraModal.open, true)
  assert.equal(calls.length, 0)
  await vm.confirmPlanJiraLocalOnly()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].payload.version, 1)
  assert.equal(calls[0].payload.index, 1)
  assert.equal(calls[0].payload.item.title, '新增的第二项')
})

test('批量确认保留原始方案序号，跳过未勾选事项后仍绑定原行', async t => {
  const seed = { plan: 'short', assignee: 'u_pm', priority: 'high', start_date: '2026-06-01',
    due_date: '2026-06-05', create_jira: false }
  const { vm, calls, open } = mountAiModal(t, {
    detailVersion: 6,
    extractedTasks: [{ ...seed, title: '甲', plan_index: 0 }, { ...seed, title: '乙', plan_index: 3 }]
  })
  await open()
  vm.rows.value[0].selected = false
  await vm.submitBatch()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].version, 6)
  assert.equal(calls[0].tasks.length, 1)
  assert.equal(calls[0].tasks[0].plan_index, 3)
  assert.equal(calls[0].tasks[0].title, '乙')
})

test('报告有草稿时后台更新不可借用新版本覆盖，也不可拿旧计划建单', async t => {
  const writes = []
  const { vm, props, calls } = mountWorkspace(t, { reportApi: {
    saveIncidentReport: async (project, event, payload) => {
      writes.push(payload.version)
      return makeDetail({ version: payload.version + 1 })
    }
  } })
  vm.form.scenario = '本页草稿'
  vm.markDirty()
  props.detail = makeDetail({ version: 1 })
  await flush()
  assert.equal(vm.form.scenario, '本页草稿')
  await vm.handleSaveReport()
  assert.deepEqual(writes, [])
  assert.equal(vm.dirty.value, true)
  assert.match(vm.conflictMsg.value, /更新|变化/)
  await vm.handleConfirmPlanItem('short', 0)
  assert.equal(vm.planJiraModal.open, false)
  assert.equal(calls.length, 0)
})

test('报告只允许对没有本地未保存修改的当前质检通过版本做群体评审', async t => {
  const decisions = []
  const { vm, props } = mountWorkspace(t, { reportApi: {
    groupReviewIncidentReport: async (project, event, payload) => {
      decisions.push(payload.decision)
      return makeDetail({ version: payload.version + 1 })
    }
  } })
  props.detail = { ...makeDetail(), can_group_review: true, quality_review: { passed: true } }
  await flush()
  await vm.handleGroupReview('approve')
  assert.deepEqual(decisions, [])
  props.detail = { ...props.detail, report_stage: 'ai_checked', version: 2 }
  await flush()
  vm.markDirty()
  await vm.handleGroupReview('approve')
  assert.deepEqual(decisions, [])
  vm.dirty.value = false
  await vm.handleGroupReview('approve')
  assert.deepEqual(decisions, ['approve'])
})

test('目录恢复后，批量和单项保持默认 YWFW 并保留人工选择', async t => {
  const batch = mountAiModal(t, { detailVersion: 0, systems: [], eventSystem: 'UNKNOWN' })
  await batch.open()
  const [first, second] = batch.vm.rows.value
  assert.equal(first.jira_project_key, 'YWFW')
  batch.vm.onRowProjectKeyChange(second, 'PAY_CORE')
  batch.vm.jiraOpts.systems.value = SYNTH_SYSTEMS
  batch.vm.jiraOpts.catalogState.value = 'ready'
  batch.vm.applyMatchedEventSystemToRows()
  assert.equal(first.jira_project_key, 'YWFW')
  assert.equal(second.jira_project_key, 'PAY_CORE')
  assert.equal(batch.vm.batchProjectKey.value, 'YWFW')

  const single = mountWorkspace(t, { systems: [], detail: { event: { system: 'UNKNOWN' } } })
  await single.vm.handleConfirmPlanItem('short', 0)
  await flush()
  assert.equal(single.vm.planJiraModal.project_key, 'YWFW')
  single.vm.planJiraOpts.systems.value = SYNTH_SYSTEMS
  single.vm.planJiraOpts.catalogState.value = 'ready'
  single.vm.applyPlanJiraDefaultSystem()
  assert.equal(single.vm.planJiraModal.project_key, 'YWFW')
})

test('已发布报告只补排期时，打开或取消建单都不预先保存或撤销评审', async t => {
  const saves = []
  const { vm, props, calls } = mountWorkspace(t, { reportApi: { saveIncidentReport: async (...args) => { saves.push(args) } } })
  const detail = makeDetail({ version: 7 })
  detail.report_stage = 'published'
  detail.report_data.short_plan_items[0].end_date = ''
  props.detail = detail
  await flush()
  vm.form.short_plan_items[0].end_date = '2026-06-09'
  vm.markDirty()
  await vm.handleConfirmPlanItem('short', 0)
  assert.equal(vm.planJiraModal.open, true)
  vm.closePlanJiraModal()
  assert.deepEqual(saves, [])
  assert.equal(calls.length, 0)
  assert.equal(vm.dirty.value, true)
  await vm.handleConfirmPlanItem('short', 0)
  await vm.confirmPlanJiraLocalOnly()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].payload.version, 7)
  assert.equal(calls[0].payload.item.end_date, '2026-06-09')
  assert.equal(vm.dirty.value, false)
  assert.deepEqual(saves, [])
})

test('已有时间线的文字改动和排期同时保存，不能误判成只补排期', async t => {
  const saves = []
  const { vm, props } = mountWorkspace(t, { reportApi: {
    saveIncidentReport: async (project, event, payload) => {
      saves.push(payload)
      const saved = makeDetail({ version: payload.version + 1, short_plan_items: payload.short_plan_items })
      saved.report_data.timeline = payload.timeline
      props.detail = saved
      return saved
    }
  } })
  const initial = makeDetail({ version: 3 })
  initial.report_data.timeline = [{ time: '10:00', actor: '值班同学', action: '原时间线' }]
  props.detail = initial
  await flush()
  vm.form.timeline[0].action = '已核对恢复结果'
  vm.form.short_plan_items[0].end_date = '2026-06-09'
  vm.markDirty()
  await vm.handleConfirmPlanItem('short', 0)
  assert.equal(saves.length, 1)
  assert.equal(saves[0].timeline[0].action, '已核对恢复结果')
  assert.equal(vm.planJiraModal.open, true)
})

test('更正已有工单号时先保存新号，再按最新版本绑定', async t => {
  const saves = []
  const { vm, props, calls } = mountWorkspace(t, { reportApi: {
    saveIncidentReport: async (project, event, payload) => {
      saves.push(payload)
      const saved = makeDetail({ version: payload.version + 1, short_plan_items: payload.short_plan_items })
      props.detail = saved
      return saved
    }
  } })
  const initial = makeDetail({ version: 3 })
  initial.report_data.short_plan_items[0].jira_key = 'DEMO-12'
  props.detail = initial
  await flush()
  vm.form.short_plan_items[0].jira_key = 'DEMO-13'
  vm.markDirty()
  await vm.handleConfirmPlanItem('short', 0)
  assert.equal(saves.length, 1)
  assert.equal(saves[0].short_plan_items[0].jira_key, 'DEMO-13')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].payload.version, 4)
  assert.equal(calls[0].payload.item.jira_key, 'DEMO-13')
})
