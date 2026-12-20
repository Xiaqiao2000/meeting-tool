import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// 编译真实 Vue 组件并在内存中挂载，验证事件 system 展示、检索与透传，不依赖任何真实数据或外部请求。
const compiled = new Map()
function loadSfc(relPath, modules = {}, id = 'ev-sys') {
  const key = `${relPath}:${id}`
  if (!compiled.has(key)) {
    const source = readFileSync(new URL('../src/' + relPath, import.meta.url), 'utf8')
    const code = relPath.endsWith('.vue')
      ? compileScript(parse(source).descriptor, { id, inlineTemplate: true }).content
      : source
    compiled.set(
      key,
      ts.transpileModule(code, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
      }).outputText
    )
  }
  const exports = {}
  runInNewContext(compiled.get(key), {
    exports,
    require: (reqId) => modules[reqId] ?? { default: { name: reqId } },
    AbortController,
    URL,
    setTimeout,
    clearTimeout,
    window: { confirm: () => true, history: {} },
    document: { querySelector: () => null, createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } }
  })
  return exports
}

const baseHelpers = {
  vue,
  '@/composables/useClientPagination': loadSfc('composables/useClientPagination.ts', { vue }, 'cp'),
  '@/utils/dateRangeFilter': loadSfc('utils/dateRangeFilter.ts', {}, 'drf'),
  '@/utils/format': loadSfc('utils/format.ts', {}, 'fmt'),
  '@/utils/jiraActions': loadSfc('utils/jiraActions.ts', {}, 'ja'),
  '@/utils/personalDrafts': { bringToProjectBoard: async () => true, canPublishNote: () => false, focusDraftField() {} }
}

const renderer = vue.createRenderer({
  createComment: () => ({}),
  insert() {},
  remove() {},
  parentNode: () => ({}),
  nextSibling: () => null
})

function collectVNodes(root) {
  if (Array.isArray(root)) return root.flatMap(collectVNodes)
  if (!vue.isVNode(root) || root.type === vue.Comment) return []
  const list = [root]
  if (Array.isArray(root.children)) {
    for (const child of root.children) list.push(...collectVNodes(child))
  } else if (root.children && typeof root.children === 'object') {
    for (const slot of Object.values(root.children)) {
      if (typeof slot === 'function') {
        try {
          list.push(...collectVNodes(slot({})))
        } catch {
          // 跳过需要特定作用域参数的插槽
        }
      }
    }
  }
  return list
}

function vnodeText(root) {
  return collectVNodes(root)
    .map((n) => (typeof n.children === 'string' ? n.children : ''))
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function hasClass(vnode, cls) {
  const c = vnode?.props?.class
  if (typeof c === 'string') return c.split(/\s+/).includes(cls)
  if (Array.isArray(c)) return c.some((item) => hasClass({ props: { class: item } }, cls))
  if (c && typeof c === 'object') return Boolean(c[cls])
  return false
}

const JiraSyncModalStub = { name: 'JiraSyncModal' }
const IncidentAiTasksModalStub = { name: 'IncidentAiTasksModal' }
const AppModalStub = { name: 'AppModal' }
const ResponsiveTableStub = { name: 'ResponsiveTable' }

async function mountRemediationPanel(t, { selectedEventId = null, listItems = [], detailData = null } = {}) {
  const props = vue.reactive({
    project: { id: 10, name: '合成项目', reporter: 'u1', followers: ['u2'], status: 'active' },
    liveMeeting: null,
    selectedEventId,
    refreshProject: () => {}
  })
  const calls = { list: 0, detail: 0 }
  const store = {
    state: { user: { id: 'u1', name: '张一', role: 'admin' }, groups: [], people: [] },
    selectableActivePeople: vue.ref([{ id: 'u1', name: '张一', role: 'admin' }]),
    canCreateEvent: () => true,
    canEditCollectedEventOccurredAt: () => true,
    canEditEvent: () => true,
    isArchivedProject: () => false,
    personName: (id) => (id === 'u1' ? '张一' : id),
    personOf: () => ({ active: true, role: 'member' }),
    isPickerHiddenPerson: () => false,
    toast() {},
    emitLiveSync() {},
    onLiveSync: () => () => {},
    notifyError(err) {
      throw err
    }
  }
  const api = {
    async listProjectRemediations() {
      calls.list += 1
      return structuredClone(listItems)
    },
    async getEventRemediation() {
      calls.detail += 1
      return structuredClone(detailData)
    },
    async listWorkItems() {
      return []
    }
  }
  const comp = loadSfc(
    'views/projects/ProjectEventRemediationPanel.vue',
    {
      ...baseHelpers,
      'vue-router': {
        useRoute: () => ({ path: '/projects/10', fullPath: '/projects/10', query: {} }),
        useRouter: () => ({ replace: async () => {} })
      },
      '@/api/client': { api, ApiError: class extends Error {} },
      '@/stores/app': { useAppStore: () => store },
      '@/composables/useInitialEventCollection': { useInitialEventCollection: () => vue.ref('') },
      '@/composables/useJiraStatusRefresh': { useJiraStatusRefresh() {} },
      '@/components/ResponsiveTable.vue': { default: ResponsiveTableStub },
      '@/components/JiraSyncModal.vue': { default: JiraSyncModalStub },
      './IncidentAiTasksModal.vue': { default: IncidentAiTasksModalStub },
      '@/components/AppModal.vue': { default: AppModalStub }
    },
    'rem-panel'
  ).default

  const ui = { props, calls, tree: null }
  const app = renderer.createApp({
    setup() {
      const render = comp.setup(props, { expose() {}, emit() {} })
      return () => {
        ui.tree = render({}, [])
        return null
      }
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await setImmediate()
  await vue.nextTick()
  return ui
}

test('ProjectEventRemediationPanel 列表：仅展示 event.system，检索兼容 event.system 与采集范围 system_ids', async (t) => {
  const listItems = [
    {
      id: 1,
      project_id: 10,
      title: '支付网关超时',
      description: '接口响应慢',
      detail_url: '',
      recorder: 'system',
      recorder_name: '系统自动采集',
      updated_at: '2026-12-01T10:00:00+08:00',
      version: 1,
      occurred_at: '2026-12-01T09:30:00+08:00',
      source: 'collected',
      jira_key: 'INC-1001',
      system: '  核心支付系统  ',
      system_ids: ['COLLECT-SCOPE-901'],
      affected_service: '收银台服务',
      owner: 'u1',
      owner_name: '张一',
      total: 2,
      done: 1,
      overdue: 0,
      project_count: 1
    },
    {
      id: 2,
      project_id: 10,
      title: '人工登记巡检告警',
      description: '手工录入记录',
      detail_url: '',
      recorder: 'u1',
      recorder_name: '张一',
      updated_at: '2026-12-02T10:00:00+08:00',
      version: 1,
      occurred_at: '2026-12-02T09:00:00+08:00',
      source: 'manual',
      jira_key: null,
      system: '',
      system_ids: ['COLLECT-MANUAL-902'],
      affected_service: '对账任务',
      owner: 'u1',
      owner_name: '张一',
      total: 0,
      done: 0,
      overdue: 0,
      project_count: 1
    },
    {
      id: 3,
      project_id: 10,
      title: '无系统字段采集事件',
      description: '未返回业务系统名',
      detail_url: '',
      recorder: 'system',
      recorder_name: '系统自动采集',
      updated_at: '2026-12-03T10:00:00+08:00',
      version: 1,
      occurred_at: '2026-12-03T09:00:00+08:00',
      source: 'collected',
      jira_key: 'INC-1003',
      system: '   ',
      system_ids: ['COLLECT-BLANK-903'],
      owner: 'u1',
      owner_name: '张一',
      total: 1,
      done: 0,
      overdue: 0,
      project_count: 1
    }
  ]

  const ui = await mountRemediationPanel(t, { selectedEventId: null, listItems })
  const searchInput = collectVNodes(ui.tree).find(
    (n) => n.type === 'input' && hasClass(n, 'rem-search-input')
  )
  assert.ok(searchInput, '应渲染列表搜索框')
  assert.match(searchInput.props.placeholder, /系统/)

  const listRows = () => collectVNodes(ui.tree).filter((n) => n.type === 'tr' && hasClass(n, 'rem-click-row'))
  assert.equal(listRows().length, 3)

  const [row1, row2, row3] = listRows()
  const row1Text = vnodeText(row1)
  assert.match(row1Text, /核心支付系统/)
  assert.match(row1Text, /收银台服务/)
  assert.doesNotMatch(row1Text, /COLLECT-SCOPE-901/)
  const row1SysTags = collectVNodes(row1).filter((n) => hasClass(n, 'rem-sys-tag'))
  assert.equal(row1SysTags.length, 1)
  assert.equal(vnodeText(row1SysTags[0]), '核心支付系统')

  assert.doesNotMatch(vnodeText(row2), /COLLECT-MANUAL-902/)
  assert.equal(collectVNodes(row2).filter((n) => hasClass(n, 'rem-sys-tag')).length, 0)
  assert.doesNotMatch(vnodeText(row3), /COLLECT-BLANK-903/)
  assert.equal(collectVNodes(row3).filter((n) => hasClass(n, 'rem-sys-tag')).length, 0)

  // 按 event.system 检索可命中事件 1
  searchInput.props['onUpdate:modelValue']('核心支付')
  await vue.nextTick()
  assert.equal(listRows().length, 1)
  assert.match(vnodeText(listRows()[0]), /支付网关超时/)

  // 保留按采集范围 system_ids 检索能力，但列表行仍不把 system_ids 当所属系统展示
  searchInput.props['onUpdate:modelValue']('COLLECT-SCOPE-901')
  await vue.nextTick()
  assert.equal(listRows().length, 1)
  assert.match(vnodeText(listRows()[0]), /支付网关超时/)
  assert.doesNotMatch(vnodeText(listRows()[0]), /COLLECT-SCOPE-901/)

  searchInput.props['onUpdate:modelValue']('COLLECT-BLANK-903')
  await vue.nextTick()
  assert.equal(listRows().length, 1)
  assert.match(vnodeText(listRows()[0]), /无系统字段采集事件/)
  assert.equal(collectVNodes(listRows()[0]).filter((n) => hasClass(n, 'rem-sys-tag')).length, 0)
  assert.doesNotMatch(vnodeText(listRows()[0]), /COLLECT-BLANK-903/)
})

test('ProjectEventRemediationPanel 详情：区分所属系统与原始事实采集范围，并向 Jira/AI 弹窗透传新字段', async (t) => {
  const detailData = {
    event: {
      id: 11,
      project_id: 10,
      title: '订单创建失败',
      description: '下单接口超时',
      detail_url: '',
      recorder: 'system',
      recorder_name: '系统自动采集',
      updated_at: '2026-12-05T10:00:00+08:00',
      version: 2,
      occurred_at: '2026-12-05T09:00:00+08:00',
      source: 'collected',
      jira_key: 'INC-2001',
      system: '  订单中心  ',
      system_ids: ['SCOPE-ONLY-11', 'SCOPE-ONLY-12'],
      affected_service: '下单服务'
    },
    version: 0,
    owner: 'u1',
    owner_name: '张一',
    short_plan: '扩容连接池',
    long_plan: '链路治理',
    can_manage: true,
    jira_gateway: true,
    jira_create_configured: false,
    projects: [{ id: 10, name: '合成项目', event_id: 11 }],
    tasks: [
      {
        id: 501,
        version: 3,
        plan: 'short',
        title: '补充连接池监控',
        assignee: 'u1',
        assignee_name: '张一',
        priority: 'high',
        due_date: '2026-12-20',
        block_reason: '',
        done: false,
        can_toggle: true,
        can_create_jira: true,
        jira_key: null,
        sync_state: 'unlinked',
        jira_status: null,
        sync_error: ''
      },
      {
        id: 502,
        version: 4,
        plan: 'long',
        title: '拆分结算链路',
        assignee: 'u1',
        assignee_name: '张一',
        priority: 'medium',
        due_date: '2026-12-28',
        block_reason: '',
        done: false,
        can_toggle: true,
        can_create_jira: true,
        jira_key: null,
        sync_state: 'unlinked',
        jira_status: null,
        sync_error: '',
        system: '  结算中心  '
      }
    ]
  }

  const ui = await mountRemediationPanel(t, { selectedEventId: 11, detailData })
  const metaStrip = collectVNodes(ui.tree).find((n) => hasClass(n, 'rem-meta-strip'))
  assert.ok(metaStrip, '应渲染详情头部元数据条')
  const metaText = vnodeText(metaStrip)
  assert.match(metaText, /所属系统 订单中心/)
  assert.doesNotMatch(metaText, /SCOPE-ONLY-11|SCOPE-ONLY-12/)

  const factsGrid = collectVNodes(ui.tree).find((n) => hasClass(n, 'rem-facts-grid'))
  assert.ok(factsGrid, '应渲染原始事实区域')
  const factsText = vnodeText(factsGrid)
  assert.match(factsText, /采集范围 SCOPE-ONLY-11 SCOPE-ONLY-12/)
  assert.doesNotMatch(factsText, /所属系统/)

  // 验证向 IncidentAiTasksModal 透传（含 version: 0 与 @refresh）
  const aiModal = collectVNodes(ui.tree).find((n) => n.type === IncidentAiTasksModalStub)
  assert.ok(aiModal, '应渲染 IncidentAiTasksModal')
  assert.equal(aiModal.props['event-system'], '  订单中心  ')
  assert.equal(aiModal.props['detail-version'], 0)
  assert.equal(aiModal.props['jira-gateway'], true)
  assert.equal(aiModal.props['jira-create-configured'], false)
  const beforeDetailCalls = ui.calls.detail
  await aiModal.props.onRefresh()
  assert.equal(ui.calls.detail, beforeDetailCalls + 1)

  // 切换到「整改待办与 Jira 跟进」工作区并点击「转 Jira」按钮，验证 JiraSyncModal 透传
  const tasksTab = collectVNodes(ui.tree).find(
    (n) => n.type === 'button' && hasClass(n, 'rem-ws-tab') && vnodeText(n).includes('整改待办与 Jira 跟进')
  )
  assert.ok(tasksTab)
  tasksTab.props.onClick()
  await vue.nextTick()

  const jiraBtns = collectVNodes(ui.tree).filter(
    (n) => n.type === 'button' && hasClass(n, 'link-action') && vnodeText(n) === '转 Jira'
  )
  assert.equal(jiraBtns.length, 2)

  // 任务 1 无 task.system，应回落到 detail.event.system
  jiraBtns[0].props.onClick()
  await vue.nextTick()
  let jiraModal = collectVNodes(ui.tree).find((n) => n.type === JiraSyncModalStub)
  assert.equal(jiraModal.props.open, true)
  assert.equal(jiraModal.props.todos[0].system, '订单中心')
  assert.equal(jiraModal.props.remediation.eventSystem, '订单中心')
  assert.equal(jiraModal.props.remediation.jiraCreateConfigured, false)

  // 任务 2 自带 task.system，优先透传任务自身 system
  jiraBtns[1].props.onClick()
  await vue.nextTick()
  jiraModal = collectVNodes(ui.tree).find((n) => n.type === JiraSyncModalStub)
  assert.equal(jiraModal.props.todos[0].system, '结算中心')
  assert.equal(jiraModal.props.remediation.eventSystem, '结算中心')

  // 无 system 的事件详情头部不得回退展示 system_ids；原始事实区单独标注「采集范围」
  const noSysUi = await mountRemediationPanel(t, {
    selectedEventId: 12,
    detailData: {
      ...detailData,
      event: {
        ...detailData.event,
        id: 12,
        source: 'manual',
        system: '   ',
        system_ids: ['FALLBACK-FORBIDDEN-99']
      }
    }
  })
  const noSysMeta = collectVNodes(noSysUi.tree).find((n) => hasClass(n, 'rem-meta-strip'))
  const noSysText = vnodeText(noSysMeta)
  assert.doesNotMatch(noSysText, /所属系统/)
  assert.doesNotMatch(noSysText, /FALLBACK-FORBIDDEN-99/)

  const noSysFacts = collectVNodes(noSysUi.tree).find((n) => hasClass(n, 'rem-facts-grid'))
  const noSysFactsText = vnodeText(noSysFacts)
  assert.match(noSysFactsText, /采集范围 FALLBACK-FORBIDDEN-99/)
  assert.doesNotMatch(noSysFactsText, /所属系统/)

  // 无 system 时打开转 Jira 也不得回退使用 system_ids
  const noSysTasksTab = collectVNodes(noSysUi.tree).find(
    (n) => n.type === 'button' && hasClass(n, 'rem-ws-tab') && vnodeText(n).includes('整改待办与 Jira 跟进')
  )
  noSysTasksTab.props.onClick()
  await vue.nextTick()
  const noSysJiraBtn = collectVNodes(noSysUi.tree).find(
    (n) => n.type === 'button' && hasClass(n, 'link-action') && vnodeText(n) === '转 Jira'
  )
  noSysJiraBtn.props.onClick()
  await vue.nextTick()
  const noSysJiraModal = collectVNodes(noSysUi.tree).find((n) => n.type === JiraSyncModalStub)
  assert.equal(noSysJiraModal.props.todos[0].system, undefined)
  assert.equal(noSysJiraModal.props.remediation.eventSystem, '')
})

test('MeetingEventList：有 system 时折叠行与展开详情均展示，缺失时不误用 system_ids', async (t) => {
  const comp = loadSfc('views/meetings/MeetingEventList.vue', baseHelpers, 'meeting-ev').default
  const props = vue.reactive({
    events: [
      {
        id: 21,
        project_id: 10,
        title: '渠道网关超时',
        description: '',
        detail_url: '',
        recorder: 'system',
        recorder_name: '系统自动采集',
        updated_at: '2026-12-10T10:00:00+08:00',
        version: 1,
        occurred_at: '2026-12-10T09:15:00+08:00',
        source: 'collected',
        jira_key: 'INC-3001',
        system: '  渠道网关  ',
        system_ids: ['MEETING-SCOPE-21'],
        affected_service: '渠道入口',
        handle_process: '切换备用节点',
        reasons: ['仍有逾期待办'],
        owner_name: '李四',
        short_plan: '限流保护',
        long_plan: '容灾改造',
        total: 1,
        done: 0,
        overdue: 1,
        tasks: [
          {
            id: 701,
            plan: 'short',
            title: '配置熔断阈值',
            assignee_name: '李四',
            done: false,
            due_date: '2026-12-18',
            block_reason: ''
          }
        ]
      },
      {
        id: 22,
        project_id: 10,
        title: '手工登记巡检异常',
        description: '',
        detail_url: '',
        recorder: 'u1',
        recorder_name: '张一',
        updated_at: '2026-12-11T10:00:00+08:00',
        version: 1,
        occurred_at: null,
        source: 'manual',
        jira_key: null,
        system: '   ',
        system_ids: ['MEETING-SCOPE-22'],
        reasons: ['周期内新发'],
        owner_name: '王五',
        short_plan: '',
        long_plan: '',
        total: 0,
        done: 0,
        overdue: 0,
        tasks: []
      }
    ]
  })

  let tree = null
  const app = renderer.createApp({
    setup() {
      const render = comp.setup(props, { expose() {}, emit() {} })
      return () => {
        tree = render({ $slots: {} }, [])
        return null
      }
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await vue.nextTick()

  const articles = () => collectVNodes(tree).filter((n) => n.type === 'article')
  assert.equal(articles().length, 2)

  // 折叠行：事件 21 显示系统标签、不显示 system_ids；事件 22 不显示系统标签也不显示 system_ids
  const [art1, art2] = articles()
  const art1Row = collectVNodes(art1).find((n) => n.type === 'button' && hasClass(n, 'event-row'))
  const art2Row = collectVNodes(art2).find((n) => n.type === 'button' && hasClass(n, 'event-row'))
  assert.equal(collectVNodes(art1Row).filter((n) => hasClass(n, 'event-system-tag')).length, 1)
  assert.match(vnodeText(art1Row), /渠道网关/)
  assert.doesNotMatch(vnodeText(art1Row), /MEETING-SCOPE-21/)
  assert.equal(collectVNodes(art2Row).filter((n) => hasClass(n, 'event-system-tag')).length, 0)
  assert.doesNotMatch(vnodeText(art2Row), /MEETING-SCOPE-22/)

  // 展开事件 21：详情展示「所属系统 渠道网关」，不展示 system_ids，保留原有字段
  art1Row.props.onClick()
  await vue.nextTick()
  const detail1 = collectVNodes(articles()[0]).find((n) => hasClass(n, 'event-detail'))
  const detail1Text = vnodeText(detail1)
  assert.match(detail1Text, /所属系统 渠道网关/)
  assert.match(detail1Text, /影响服务 渠道入口/)
  assert.match(detail1Text, /配置熔断阈值/)
  assert.doesNotMatch(detail1Text, /MEETING-SCOPE-21/)

  // 展开事件 22：不显示「所属系统」也不回退 system_ids
  const art2RowLatest = collectVNodes(articles()[1]).find((n) => n.type === 'button' && hasClass(n, 'event-row'))
  art2RowLatest.props.onClick()
  await vue.nextTick()
  const detail2 = collectVNodes(articles()[1]).find((n) => hasClass(n, 'event-detail'))
  const detail2Text = vnodeText(detail2)
  assert.doesNotMatch(detail2Text, /所属系统/)
  assert.doesNotMatch(detail2Text, /MEETING-SCOPE-22/)
})

test('ProjectEventRecordModals 补录故障时间弹窗：展示 event.system，不回退 system_ids', async (t) => {
  const store = {
    state: { user: { id: 'u1', name: '张一' } },
    canCreateEvent: () => true,
    canEditCollectedEventOccurredAt: () => true,
    canEditEvent: () => true,
    personName: (id) => id,
    toast() {},
    emitLiveSync() {},
    notifyError(err) {
      throw err
    }
  }
  const comp = loadSfc(
    'views/projects/ProjectEventRecordModals.vue',
    {
      ...baseHelpers,
      '@/api/client': { api: {}, ApiError: class extends Error {} },
      '@/stores/app': { useAppStore: () => store },
      '@/components/AppModal.vue': { default: AppModalStub }
    },
    'rec-modals'
  ).default

  const props = vue.reactive({ project: { id: 10, name: '合成项目' } })
  let exposed = null
  let tree = null
  const app = renderer.createApp({
    setup() {
      const render = comp.setup(props, {
        expose(obj) {
          exposed = obj
        },
        emit() {}
      })
      return () => {
        tree = render({}, [])
        return null
      }
    }
  })
  app.mount({})
  t.after(() => app.unmount())

  exposed.openOccurredAt({
    id: 31,
    project_id: 10,
    title: '缺少发生时间的采集事件',
    description: '',
    detail_url: '',
    recorder: 'system',
    recorder_name: '系统自动采集',
    updated_at: '2026-12-10T10:00:00+08:00',
    version: 1,
    occurred_at: null,
    source: 'collected',
    level: 'P1',
    jira_key: 'INC-4001',
    system: '  账务核心  ',
    system_ids: ['BACKFILL-SCOPE-31']
  })
  await vue.nextTick()
  let card = collectVNodes(tree).find((n) => hasClass(n, 'collected-readonly-card'))
  assert.ok(card)
  assert.match(vnodeText(card), /账务核心/)
  assert.doesNotMatch(vnodeText(card), /BACKFILL-SCOPE-31/)

  exposed.openOccurredAt({
    id: 32,
    project_id: 10,
    title: '无系统字段的采集事件',
    description: '',
    detail_url: '',
    recorder: 'system',
    recorder_name: '系统自动采集',
    updated_at: '2026-12-10T10:00:00+08:00',
    version: 1,
    occurred_at: null,
    source: 'collected',
    system: '   ',
    system_ids: ['BACKFILL-SCOPE-32']
  })
  await vue.nextTick()
  card = collectVNodes(tree).find((n) => hasClass(n, 'collected-readonly-card'))
  assert.doesNotMatch(vnodeText(card), /BACKFILL-SCOPE-32/)
})

test('AuditLogView：区分 system(所属系统) 与 system_ids(采集范围) 标签与顺序', () => {
  const source = readFileSync(new URL('../src/views/common/AuditLogView.vue', import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id: 'audit-log' }).content
  const { outputText } = ts.transpileModule(script, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const store = {
    state: { user: { id: 'admin' }, groups: [], people: [] },
    personOf: () => undefined,
    toast() {},
    notifyError(err) {
      throw err
    }
  }
  const modules = {
    ...baseHelpers,
    vue: { ...vue, onMounted() {} },
    'vue-router': { RouterLink: {} },
    '@/api/client': { api: {} },
    '@/stores/app': { useAppStore: () => store }
  }
  const exports = {}
  runInNewContext(outputText, { exports, require: (id) => modules[id] ?? {} })
  const scope = vue.effectScope()
  const vm = scope.run(() => exports.default.setup({}, { expose() {}, emit() {} }))
  try {
    const diff = vm.buildStructuredDiff({
      id: 1,
      object_type: 'ProjectEvent',
      action: 'update',
      before: { system: '旧系统', system_ids: ['SCOPE-A'] },
      after: { system: '新系统', system_ids: ['SCOPE-A', 'SCOPE-B'] }
    })
    const pairs = Array.from(diff.changes, (c) => [c.key, c.label])
    assert.deepEqual(pairs, [
      ['system', '所属系统'],
      ['system_ids', '采集范围']
    ])
  } finally {
    scope.stop()
  }
})
