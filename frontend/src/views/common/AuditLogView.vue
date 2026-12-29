<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { AuditEntry, Meeting, Project, Todo } from '@/api/types'
import AppModal from '@/components/AppModal.vue'
import AuditRetentionControl from './AuditRetentionControl.vue'
import { useAppStore } from '@/stores/app'
import {
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  priorityLabel,
  projectStatusLabel,
  roleLabel
} from '@/utils/format'

const store = useAppStore()

const loading = ref(true)
const entries = ref<AuditEntry[]>([])
const projects = ref<Project[]>([])
const meetings = ref<Meeting[]>([])
const todos = ref<Todo[]>([])
const projectsLoaded = ref(false)
const meetingsLoaded = ref(false)

// Filters (aligned with backend /api/audit query params + local keyword)
const actorQuery = ref('')
const actionFilter = ref('')
const objectTypeFilter = ref('')
const resultFilter = ref('')
const startDate = ref('')
const endDate = ref('')
const keyword = ref('')

// Pagination
const pageSize = 20
const currentPage = ref(1)
const auditBatchSize = 200
const hasOlder = ref(false)
const loadingOlder = ref(false)
type AuditServerQuery = NonNullable<Parameters<typeof api.listAudit>[0]>
const appliedServerQuery = ref<AuditServerQuery>({})
let auditRequest = 0

// Detail Modal
const selectedEntry = ref<AuditEntry | null>(null)

interface ActionMeta {
  label: string
  cls: string
  result: string
  resultCls: string
}

interface DiffFieldItem {
  key: string
  label: string
  mode: 'change' | 'added' | 'removed' | 'context'
  beforeText: string
  afterText: string
}

interface StructuredDiff {
  context: DiffFieldItem[]
  changes: DiffFieldItem[]
  note: string
  rawBefore: string
  rawAfter: string
  hasPayload: boolean
  searchText: string
}

interface ObjectInfo {
  text: string
  to: string | null
}

const ACTION_META: Record<string, ActionMeta> = {
  report_save: { label: '保存事件报告', cls: 'tag-default', result: '成功', resultCls: 'tag-success' },
  report_ai_draft: { label: '生成事件初稿', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  report_sre_approve: { label: '事件人工复核', cls: 'tag-success', result: '通过', resultCls: 'tag-success' },
  report_ai_review: { label: '事件质量评价', cls: 'tag-processing', result: '已完成', resultCls: 'tag-default' },
  report_group_review: { label: '事件群体评审', cls: 'tag-processing', result: '已评审', resultCls: 'tag-default' },
  report_plan_item_task: { label: '计划转整改待办', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  jira_bind: { label: '绑定已有 Jira', cls: 'tag-success', result: '已绑定', resultCls: 'tag-success' },
  retention: { label: '修改保留期限', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  emergency_setup: { label: '初始化应急管理员', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  emergency_reset: { label: '重设应急管理员密码', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  emergency_login: {
    label: '兜底账号登录',
    cls: 'tag-warning tag-emergency',
    result: '成功',
    resultCls: 'tag-success'
  },
  create: { label: '创建', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  initial_collect: { label: '项目首次采集', cls: 'tag-processing', result: '排队中', resultCls: 'tag-processing' },
  collect: { label: '手动采集', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  update: { label: '修改', cls: 'tag-default', result: '成功', resultCls: 'tag-success' },
  delete: { label: '删除', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  delete_requested: {
    label: '联动删除排队',
    cls: 'tag-warning',
    result: '待同步',
    resultCls: 'tag-warning'
  },
  import: { label: '批量导入', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  lock: { label: '锁定议程', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  start: { label: '开始会议', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  end: { label: '结束会议', cls: 'tag-success', result: '成功', resultCls: 'tag-success' },
  void: { label: '作废会议', cls: 'tag-warning', result: '成功', resultCls: 'tag-success' },
  restore: { label: '恢复', cls: 'tag-success', result: '成功', resultCls: 'tag-success' },
  minutes_revise: { label: '修订会议纪要', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  report: { label: '提交/更新汇报', cls: 'tag-success', result: '成功', resultCls: 'tag-success' },
  conclusion: {
    label: '更新会议结论',
    cls: 'tag-processing',
    result: '成功',
    resultCls: 'tag-success'
  },
  conclusion_link: {
    label: '关联执行任务',
    cls: 'tag-processing',
    result: '成功',
    resultCls: 'tag-success'
  },
  conclusion_unlink: {
    label: '解除执行任务关联',
    cls: 'tag-warning',
    result: '成功',
    resultCls: 'tag-success'
  },
  finalize: {
    label: '确认定稿',
    cls: 'tag-success',
    result: '成功',
    resultCls: 'tag-success'
  },
  revise: {
    label: '开启修订',
    cls: 'tag-processing',
    result: '成功',
    resultCls: 'tag-success'
  },
  jira_submit: {
    label: '提交转 Jira',
    cls: 'tag-processing',
    result: '排队中',
    resultCls: 'tag-processing'
  },
  jira_verify: { label: '人工核实 Jira', cls: 'tag-success', result: '已核实', resultCls: 'tag-success' },
  jira_retry: {
    label: '重试 Jira 同步',
    cls: 'tag-warning',
    result: '排队中',
    resultCls: 'tag-processing'
  },
  jira_done: { label: 'Jira 同步完成', cls: 'tag-success', result: '成功', resultCls: 'tag-success' },
  jira_synced: { label: 'Jira 同步完成', cls: 'tag-success', result: '成功', resultCls: 'tag-success' },
  jira_failed: { label: 'Jira 同步失败', cls: 'tag-error', result: '失败', resultCls: 'tag-error' },
  jira_uncertain: {
    label: 'Jira 状态待确认',
    cls: 'tag-warning',
    result: '待同步',
    resultCls: 'tag-warning'
  },
  writing_settings: { label: '更新写作配置', cls: 'tag-default', result: '成功', resultCls: 'tag-success' },
  push_contact: {
    label: '更新提醒手机号',
    cls: 'tag-default',
    result: '成功',
    resultCls: 'tag-success'
  },
  // Historical actions kept for full backwards compatibility
  login: { label: '登录', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  logout: { label: '退出登录', cls: 'tag-default', result: '成功', resultCls: 'tag-success' },
  login_failed: { label: '登录失败', cls: 'tag-error', result: '失败', resultCls: 'tag-error' },
  agenda: { label: '调整议程', cls: 'tag-default', result: '成功', resultCls: 'tag-success' },
  present: { label: '切换演示项目', cls: 'tag-processing', result: '成功', resultCls: 'tag-success' },
  export_execution: {
    label: '导出执行版纪要',
    cls: 'tag-processing',
    result: '成功',
    resultCls: 'tag-success'
  },
  export_km: {
    label: '导出KM版纪要',
    cls: 'tag-processing',
    result: '成功',
    resultCls: 'tag-success'
  }
}

const OBJECT_TYPE_LABELS: Record<string, string> = {
  AuditRetention: '审计日志保留期限',
  AssistantSettings: '工具助手模型配置',
  Person: '人员账号',
  ProjectGroup: '项目分组',
  Project: '项目',
  ProjectSummary: '项目总结',
  ProjectNote: '项目留言板',
  Milestone: '里程碑',
  Todo: '待办',
  ProjectEvent: '事件记录',
  EventRemediation: '事件整改',
  RemediationTask: '整改待办',
  SummaryPushRule: '推送任务',
  Meeting: '会议',
  QuarterlySummary: '季度总结',
  ProjectQuarterlySummary: '项目季度总结',
  WritingReport: '工作总结',
  WritingPolicy: '写作与定时草稿配置',
  WritingSettings: '写作与定时草稿配置',
  Session: '登录会话',
  Report: '会议汇报',
  Conclusion: '会议结论'
}

const GENERIC_FIELD_LABELS: Record<string, string> = {
  id: '账号',
  name: '名称',
  title: '标题',
  role: '角色',
  active: '启用状态',
  dept: '部门',
  email: '邮箱',
  status: '状态',
  priority: '优先级',
  reporter: '汇报人',
  assignee: '负责人',
  followers: '跟进人',
  recorder: '记录人',
  host: '主持人',
  attendees: '参会人',
  group_id: '所属分组',
  project_id: '关联项目',
  milestone_id: '所属里程碑',
  meeting_id: '关联会议',
  current_project_id: '当前演示项目',
  start_date: '开始日期',
  end_date: '截止日期',
  scheduled_at: '会议时间',
  voided_at: '作废时间',
  archived_at: '归档时间',
  deleted_at: '删除时间',
  occurred_at: '发生时间',
  event_system_ids: '关联事件系统',
  system: '所属系统',
  system_id: '采集系统',
  system_ids: '采集范围',
  start_time: '采集开始时间',
  end_time: '采集结束时间',
  received: '接口返回条数',
  added: '新增事件数',
  existing: '已存在事件数',
  skipped: '跳过无效条数',
  source: '事件来源',
  level: '事件级别',
  affected_service: '影响服务',
  handle_process: '处置过程',
  event_reason_type: '原因分类',
  project_name: '项目名称',
  entry: '登录入口',
  edition: '纪要版式',
  revision: '纪要版本',
  place: '会议地点',
  kind: '类型',
  order: '排序',
  risk: '风险说明',
  progress: '本期进展',
  plans: '后续计划',
  outcome: '交付成果',
  impact: '影响评估',
  next_steps: '后续推进',
  conclusion: '会议结论',
  submitted: '汇报状态',
  block_reason: '阻塞原因',
  description: '描述',
  detail_url: '详情链接',
  agenda: '会议议程',
  jira_key: 'Jira 工单',
  jira_status: 'Jira 状态',
  resolution: '核实结果',
  request_id: '原建单请求编号',
  job_id: '建单任务编号',
  request_matched: '原请求编号核对',
  title_matched: '原建单标题核对',
  sync_state: '同步状态',
  sync_error: '同步错误',
  action: '同步动作',
  detail: '同步说明',
  mobile_changed: '手机号变更',
  configured: '已配置手机号',
  lookback_days: '提醒周期（天）',
  message: '提醒正文',
  enabled: '定时推送',
  weekdays: '发送日',
  time: '发送时间',
  next_run_at: '下次推送',
  owner: '事件负责人',
  recovered: '业务已恢复',
  recovered_at: '恢复时间',
  short_plan: '短期方案',
  long_plan: '长期方案',
  plan: '整改阶段',
  due_date: '截止日期',
  done: '已完成',
  remediation_id: '关联整改',
  category: '分类',
  pinned: '置顶状态',
  content: '正文内容',
  author: '作者',
  updated_by: '最后修改人',
  include_remediation: '含事件整改待办',
  project_group_ids: '项目分组范围',
  item_kind: '事项类型',
  todo_id: '关联任务',
  tags: '自定义标签',
  event_ids: '关联事件',
  remediation_ids: '关联整改待办',
  jira_keys: '关联 Jira 工单',
  favorite: '收藏状态',
  year: '年度',
  quarter: '季度',
  scene: '写作场景',
  scope: '统计范围',
  period: '总结周期',
  style: '写作风格',
  mode: '生成模式',
  enabled_scenes: '启用写作场景',
  schedules: '定时草稿计划'
}

const REMEDIATION_TASK_FIELD_LABELS: Record<string, string> = {
  plan: '整改阶段',
  title: '待办标题',
  assignee: '负责人',
  priority: '优先级',
  due_date: '截止日期',
  done: '已完成',
  block_reason: '阻塞原因',
  jira_key: 'Jira 工单',
  jira_status: 'Jira 状态',
  sync_state: '同步状态',
  sync_error: '同步错误',
  remediation_id: '关联整改',
  project_id: '所属项目',
  meeting_id: '关联会议',
  action: '同步动作',
  detail: '同步说明'
}

const OBJECT_FIELD_LABELS: Record<string, Record<string, string>> = {
  AuditRetention: { days: '保留期限' },
  AssistantSettings: {
    mode: '配置来源', operation: '操作', key_changed: '密钥变更',
    model_id: '模型标识', previous_id: '原模型标识', enabled: '模型状态'
  },
  Person: {
    id: '账号',
    name: '姓名',
    role: '角色',
    active: '启用状态',
    dept: '部门',
    email: '邮箱',
    mobile_changed: '手机号变更',
    configured: '已配置手机号'
  },
  SummaryPushRule: {
    name: '任务名称',
    kind: '任务类型',
    group_id: '机器人 ID',
    lookback_days: '提醒周期（天）',
    include_remediation: '含事件整改待办',
    project_group_ids: '项目分组范围',
    message: '提醒正文',
    enabled: '定时推送',
    weekdays: '发送日',
    time: '发送时间',
    next_run_at: '下次推送'
  },
  EventRemediation: {
    stage: '报告阶段', generated_by: '生成方式', model_label: '所用模型', note: '复核意见',
    passed: '质检通过', score: '质检得分', decision: '评审决定', task_id: '整改待办编号',
    owner: '事件负责人',
    recovered: '业务已恢复',
    recovered_at: '恢复时间',
    short_plan: '短期方案',
    long_plan: '长期方案'
  },
  RemediationTask: REMEDIATION_TASK_FIELD_LABELS,
  EventRemediationTask: REMEDIATION_TASK_FIELD_LABELS,
  ProjectGroup: {
    name: '分组名称',
    order: '排序',
    active: '启用状态',
    kind: '分组类型'
  },
  Project: {
    name: '项目名称',
    group_id: '所属分组',
    event_system_ids: '关联事件系统',
    system_id: '采集系统',
    start_time: '采集开始时间',
    end_time: '采集结束时间',
    received: '接口返回条数',
    added: '新增事件数',
    existing: '已存在事件数',
    skipped: '跳过无效条数',
    reporter: '汇报人',
    followers: '跟进人',
    status: '项目状态',
    start_date: '开始日期',
    end_date: '截止日期',
    archived_at: '归档时间',
    deleted_at: '删除时间',
    risk: '风险说明'
  },
  ProjectSummary: {
    project_id: '所属项目',
    project_name: '项目名称',
    start_date: '周期开始',
    end_date: '周期结束',
    progress: '本期进展',
    risk: '风险说明',
    plans: '后续计划'
  },
  ProjectNote: {
    project_id: '所属项目',
    title: '经验标题',
    category: '分类',
    pinned: '置顶状态',
    favorite: '收藏状态',
    tags: '自定义标签',
    event_ids: '关联事件',
    remediation_ids: '关联整改待办',
    jira_keys: '关联 Jira 工单',
    content: '正文内容',
    author: '作者',
    updated_by: '最后修改人',
    deleted_at: '删除时间'
  },
  Milestone: {
    project_id: '所属项目',
    title: '里程碑名称',
    description: '里程碑描述',
    assignee: '负责人',
    start_date: '开始日期',
    end_date: '截止日期',
    order: '排序'
  },
  Todo: {
    project_id: '所属项目',
    milestone_id: '里程碑',
    meeting_id: '关联会议',
    title: '待办标题',
    description: '待办描述',
    progress: '当前进展',
    outcome: '交付成果',
    impact: '影响评估',
    next_steps: '后续推进',
    assignee: '负责人',
    status: '待办状态',
    priority: '优先级',
    start_date: '开始日期',
    end_date: '截止日期',
    block_reason: '阻塞原因',
    jira_key: 'Jira 工单',
    jira_status: 'Jira 状态',
    sync_state: '同步状态',
    sync_error: '同步错误',
    action: '同步动作',
    detail: '同步说明'
  },
  ProjectEvent: {
    project_id: '所属项目',
    title: '事件标题',
    occurred_at: '发生时间',
    source: '事件来源',
    level: '事件级别',
    system: '所属系统',
    system_ids: '采集范围',
    jira_key: 'Jira 工单',
    affected_service: '影响服务',
    event_reason_type: '原因分类',
    handle_process: '处置过程',
    description: '事件描述',
    detail_url: '详情链接',
    recorder: '记录人'
  },
  Meeting: {
    title: '会议标题',
    kind: '会议类型',
    start_date: '周期开始',
    end_date: '周期结束',
    scheduled_at: '会议时间',
    place: '会议地点',
    attendees: '参会人',
    host: '主持人',
    status: '会议状态',
    voided_at: '作废时间',
    edition: '纪要版式',
    revision: '纪要版本',
    current_project_id: '当前演示项目',
    agenda: '会议议程',
    project_id: '关联项目',
    submitted: '汇报状态',
    progress: '本期进展',
    risk: '风险与阻塞',
    plans: '后续计划',
    conclusion: '会议结论',
    item_kind: '事项类型',
    todo_id: '关联任务'
  },
  WritingReport: {
    title: '总结标题',
    scene: '写作场景',
    scope: '统计范围',
    project_id: '所属项目',
    period: '总结周期',
    start_date: '周期开始',
    end_date: '周期结束',
    status: '定稿状态',
    mode: '生成模式',
    style: '写作风格'
  },
  WritingPolicy: { scenes: '启用写作场景', schedules: '定时草稿计划' },
  WritingSettings: {
    enabled_scenes: '启用写作场景',
    schedules: '定时草稿计划'
  }
}

const REMEDIATION_TASK_FIELD_ORDER = [
  'done',
  'plan',
  'title',
  'assignee',
  'priority',
  'due_date',
  'block_reason',
  'action',
  'jira_key',
  'detail',
  'sync_state',
  'sync_error',
  'project_id',
  'meeting_id',
  'remediation_id'
]

const PREFERRED_FIELD_ORDER: Record<string, string[]> = {
  Person: ['role', 'active', 'name', 'dept', 'email', 'mobile_changed', 'configured', 'id'],
  SummaryPushRule: [
    'name',
    'kind',
    'group_id',
    'enabled',
    'weekdays',
    'time',
    'lookback_days',
    'include_remediation',
    'project_group_ids',
    'message',
    'next_run_at'
  ],
  EventRemediation: ['owner', 'recovered', 'recovered_at', 'short_plan', 'long_plan'],
  RemediationTask: REMEDIATION_TASK_FIELD_ORDER,
  EventRemediationTask: REMEDIATION_TASK_FIELD_ORDER,
  ProjectGroup: ['name', 'active', 'order', 'kind'],
  Project: [
    'status',
    'name',
    'reporter',
    'followers',
    'group_id',
    'event_system_ids',
    'system_id',
    'start_time',
    'end_time',
    'received',
    'added',
    'existing',
    'skipped',
    'start_date',
    'end_date',
    'archived_at',
    'deleted_at',
    'risk'
  ],
  ProjectSummary: ['project_id', 'start_date', 'end_date', 'progress', 'risk', 'plans'],
  ProjectNote: ['title', 'category', 'pinned', 'content', 'author', 'updated_by', 'project_id', 'deleted_at'],
  Milestone: ['title', 'assignee', 'start_date', 'end_date', 'description', 'order', 'project_id'],
  Todo: [
    'status',
    'assignee',
    'priority',
    'start_date',
    'end_date',
    'block_reason',
    'title',
    'milestone_id',
    'description',
    'progress',
    'outcome',
    'impact',
    'next_steps',
    'action',
    'jira_key',
    'detail',
    'sync_state',
    'sync_error',
    'meeting_id',
    'project_id'
  ],
  ProjectEvent: [
    'title',
    'occurred_at',
    'source',
    'level',
    'system',
    'system_ids',
    'jira_key',
    'affected_service',
    'event_reason_type',
    'handle_process',
    'description',
    'detail_url',
    'recorder',
    'project_id'
  ],
  Meeting: [
    'status',
    'voided_at',
    'edition',
    'revision',
    'submitted',
    'progress',
    'risk',
    'plans',
    'conclusion',
    'item_kind',
    'todo_id',
    'agenda',
    'title',
    'kind',
    'scheduled_at',
    'place',
    'start_date',
    'end_date',
    'attendees',
    'host',
    'current_project_id'
  ],
  WritingReport: ['status', 'title', 'scope', 'project_id', 'period', 'start_date', 'end_date', 'scene', 'mode', 'style'],
  WritingPolicy: ['scenes', 'schedules'],
  WritingSettings: ['enabled_scenes', 'schedules']
}

const IGNORED_DIFF_KEYS = new Set([
  'version',
  'updated_at',
  'created_at',
  'completed_at',
  'assignee_name',
  'recorder_name',
  'owner_name',
  'overdue',
  'jira_gateway',
  'group_kind',
  'event_count',
  'last_event_at',
  'jira_assignee_name',
  'jira_assignee_account',
  'author_name',
  'updated_by_name',
  'can_edit',
  'can_delete',
  'can_pin'
])

const PROJECT_NOTE_CATEGORY_LABELS: Record<string, string> = {
  architecture: '架构与链路',
  release: '发布与变更',
  troubleshooting: '排障经验',
  onboarding: '交接必读',
  other: '其他'
}

const TODO_STATUS_LABELS: Record<string, string> = {
  open: '未开始',
  doing: '进行中',
  done: '已完成'
}

const JIRA_ACTION_LABELS: Record<string, string> = {
  create: '创建工单',
  update: '更新工单',
  delete: '删除工单'
}

const SYNC_STATE_LABELS: Record<string, string> = {
  unlinked: '未转',
  queued: '排队中',
  running: '同步中',
  synced: '已同步',
  failed: '同步失败',
  uncertain: '待确认'
}

function isRecord(val: unknown): val is Record<string, unknown> {
  return Boolean(val && typeof val === 'object' && !Array.isArray(val))
}

function isEmptyValue(val: unknown): boolean {
  if (val === null || val === undefined || val === '') return true
  if (Array.isArray(val)) return val.length === 0
  return false
}

function valuesEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if ((a === null || a === undefined || a === '') && (b === null || b === undefined || b === '')) {
    return true
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return false
    return a.every((item, idx) => valuesEqual(item, b[idx]))
  }
  if (isRecord(a) && isRecord(b)) {
    const ka = Object.keys(a)
    const kb = Object.keys(b)
    if (ka.length !== kb.length) return false
    return ka.every((k) => valuesEqual(a[k], b[k]))
  }
  return false
}

function truncateText(text: string, maxLen = 28): string {
  if (!text) return ''
  const singleLine = text.replace(/\s+/g, ' ').trim()
  if (singleLine.length <= maxLen) return singleLine
  return `${singleLine.slice(0, maxLen)}…`
}

function splitDateTime(iso: string | null | undefined): { date: string; time: string; full: string } {
  const full = formatDateTime(iso)
  if (full === '—') return { date: '—', time: '', full }
  const parts = full.split(' ')
  return { date: parts[0] || full, time: parts[1] || '', full }
}

function actionMetaOf(action: string, objectType?: string): ActionMeta {
  const base =
    ACTION_META[action] || {
      label: action || '未知动作',
      cls: 'tag-default',
      result: '成功',
      resultCls: 'tag-success'
    }
  if (action === 'restore') {
    if (objectType === 'Project') return { ...base, label: '恢复项目' }
    if (objectType === 'Meeting') return { ...base, label: '恢复会议' }
  }
  if (action === 'delete' && objectType === 'Project') {
    return { ...base, label: '删除项目' }
  }
  if (action === 'import') {
    if (objectType === 'Person') return { ...base, label: '导入人员' }
    if (objectType === 'Todo') return { ...base, label: '导入待办' }
  }
  return base
}

function actionOptionLabel(action: string): string {
  return actionMetaOf(action).label
}

function entryResultBadge(entry: AuditEntry): { label: string; cls: string } {
  const r = entry.result
  if (r === 'queued') return { label: '排队中', cls: 'tag-processing' }
  if (r === 'skipped') return { label: '已跳过', cls: 'tag-default' }
  if (r === 'failed') return { label: '失败', cls: 'tag-error' }
  if (r === 'pending') return { label: '待同步', cls: 'tag-warning' }
  if (r === 'success') return { label: '成功', cls: 'tag-success' }
  const fallback = actionMetaOf(entry.action, entry.object_type)
  return { label: fallback.result, cls: fallback.resultCls }
}

function formatDiffPayload(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—'
  if (typeof val === 'string') return val
  try {
    if (isRecord(val) && Object.keys(val).length === 0) return '—'
    if (Array.isArray(val) && val.length === 0) return '—'
    return JSON.stringify(val, null, 2)
  } catch {
    return String(val)
  }
}

function objectTypeLabelOf(type: string): string {
  if (type === 'EventRemediationTask') return '整改待办'
  return OBJECT_TYPE_LABELS[type] || type || '其他'
}

function actorParts(actor: string): { primary: string; secondary: string; full: string } {
  if (!actor) return { primary: '—', secondary: '', full: '—' }
  if (actor === 'jira-worker') {
    return {
      primary: 'Jira 同步服务',
      secondary: '',
      full: 'Jira 同步服务'
    }
  }
  const found = store.personOf(actor)
  if (found && found.name && found.name !== actor) {
    return { primary: found.name, secondary: actor, full: `${found.name} (${actor})` }
  }
  return { primary: actor, secondary: '', full: actor }
}

function actorDisplay(actor: string): string {
  return actorParts(actor).full
}

const projectMap = computed(() => {
  const m = new Map<string, Project>()
  for (const p of projects.value) m.set(String(p.id), p)
  return m
})

const meetingMap = computed(() => {
  const m = new Map<string, Meeting>()
  for (const x of meetings.value) m.set(String(x.id), x)
  return m
})

const todoMap = computed(() => {
  const m = new Map<string, Todo>()
  for (const t of todos.value) m.set(String(t.id), t)
  return m
})

function fieldLabelOf(objectType: string, key: string): string {
  return OBJECT_FIELD_LABELS[objectType]?.[key] || GENERIC_FIELD_LABELS[key] || key
}

function projectRefText(projectId: unknown): string {
  if (projectId === null || projectId === undefined || projectId === '') return '未指定'
  const idStr = String(projectId)
  const p = projectMap.value.get(idStr)
  return p ? `${p.name} (#${idStr})` : `项目 #${idStr}`
}

function meetingRefText(meetingId: unknown): string {
  if (meetingId === null || meetingId === undefined || meetingId === '') return '未指定'
  const idStr = String(meetingId)
  const m = meetingMap.value.get(idStr)
  return m ? `${m.title} (#${idStr})` : `会议 #${idStr}`
}

function formatAuditRole(val: unknown): string {
  const r = String(val)
  if (r === 'leader') return '历史角色'
  return roleLabel(r)
}

function formatPersonValue(username: unknown): string {
  if (username === null || username === undefined || username === '') return '未指定'
  const raw = String(username)
  const found = store.personOf(raw)
  return found?.name || raw
}

function formatFieldValue(objectType: string, key: string, val: unknown): string {
  if (objectType === 'AuditRetention' && key === 'days') {
    return val === null ? '长期保留' : String(val) + ' 天'
  }
  if (objectType === 'AssistantSettings') {
    if (key === 'key_changed') return val ? '是' : '否'
    if (key === 'enabled') return val == null ? '—' : val ? '已启用' : '已停用'
    if (key === 'model_id' || key === 'previous_id') return String(val || '—')
    const labels: Record<string, string> = {
      custom: '后台配置', deployment: '部署配置', offline: '本地检索',
      save: '保存接入', disable: '切换到本地检索', reset: '恢复部署配置',
      resume: '恢复模型服务', enable_model: '启用模型', disable_model: '停用模型',
      set_default: '设为全站默认', remove: '移除模型'
    }
    return labels[String(val)] || '—'
  }
  if (val === null || val === undefined || val === '') {
    if (
      key === 'start_date' ||
      key === 'end_date' ||
      key === 'due_date' ||
      key === 'scheduled_at' ||
      key === 'start_time' ||
      key === 'end_time' ||
      key === 'recovered_at'
    ) {
      return '未设置'
    }
    if (key === 'next_run_at') return '未排期'
    if (key === 'occurred_at') return '待补录'
    if (key === 'voided_at') return '未作废'
    if (key === 'archived_at') return '未归档'
    if (key === 'deleted_at') return '未删除'
    if (key === 'group_id') return objectType === 'SummaryPushRule' ? '未配置' : '未分组'
    if (key === 'meeting_id') return '未指定'
    if (
      key === 'assignee' ||
      key === 'reporter' ||
      key === 'host' ||
      key === 'recorder' ||
      key === 'owner' ||
      key === 'author' ||
      key === 'updated_by'
    ) {
      return '未指定'
    }
    if (key === 'project_group_ids' && objectType === 'SummaryPushRule') {
      return '全部活跃项目'
    }
    return '空'
  }

  if (key === 'role') return formatAuditRole(val)
  if (key === 'active') return val ? '启用' : '停用'
  if (key === 'enabled' && objectType === 'SummaryPushRule') return val ? '开启' : '关闭'
  if (key === 'include_remediation' && objectType === 'SummaryPushRule') return val ? '包含' : '不包含'
  if (key === 'project_group_ids' && objectType === 'SummaryPushRule' && Array.isArray(val)) {
    if (!val.length) return '全部活跃项目'
    return val
      .map((item) => {
        const gid = Number(item)
        if (!Number.isNaN(gid)) {
          const g = store.state.groups.find((x) => x.id === gid)
          return g ? g.name : `分组 #${gid}`
        }
        return String(item)
      })
      .join('、')
  }
  if (key === 'category' && objectType === 'ProjectNote') {
    const c = String(val)
    return PROJECT_NOTE_CATEGORY_LABELS[c] || c
  }
  if (key === 'pinned' && objectType === 'ProjectNote') {
    return val ? '已置顶' : '未置顶'
  }
  if (objectType === 'EventRemediation') {
    if (key === 'passed') return val ? '是' : '否'
    if (key === 'stage' || key === 'generated_by' || key === 'decision') {
      const values: Record<string, string> = {
        draft: '草稿', sre_approved: '人工复核通过', ai_checked: '质检通过', published: '已发布',
        ai: 'AI 生成', template: '模板生成', manual: '手工填写', approve: '通过', reject: '退回'
      }
      return values[String(val)] || String(val)
    }
  }
  if (key === 'plan' && ['EventRemediation', 'RemediationTask', 'EventRemediationTask'].includes(objectType)) {
    return val === 'short' ? '短期方案' : val === 'long' ? '长期方案' : String(val)
  }
  if (key === 'weekdays' && objectType === 'SummaryPushRule' && Array.isArray(val)) {
    const names = ['一', '二', '三', '四', '五', '六', '日']
    return val.length
      ? val.map((d) => {
          const n = Number(d)
          return n >= 1 && n <= 7 ? `周${names[n - 1]}` : String(d)
        }).join('、')
      : '无'
  }
  if (key === 'submitted') return val ? '已提交' : '草稿'
  if (key === 'priority') return priorityLabel(String(val))
  if (key === 'status') {
    const s = String(val)
    if (objectType === 'Project') return projectStatusLabel(s)
    if (objectType === 'Todo') return TODO_STATUS_LABELS[s] || s
    if (objectType === 'Meeting') return meetingStatusLabel(s)
    return TODO_STATUS_LABELS[s] || projectStatusLabel(s)
  }
  if (key === 'kind') {
    const k = String(val)
    if (objectType === 'Meeting') return meetingKindLabel(k)
    if (objectType === 'ProjectGroup') {
      return k === 'events' ? '事件维护' : k === 'standard' ? '常规项目' : k
    }
    if (objectType === 'SummaryPushRule') {
      return k === 'overdue_todo'
        ? '待办逾期提醒'
        : k === 'due_soon_todo'
          ? '待办临期提醒'
          : k === 'summary'
            ? '项目总结提醒'
            : k
    }
    return k
  }
  if (key === 'item_kind') {
    const ik = String(val)
    if (ik === 'todo') return '普通待办'
    if (ik === 'short_remediation') return '短期整改'
    if (ik === 'long_remediation') return '长期整改'
    return ik
  }
  if (key === 'todo_id') {
    const idStr = String(val)
    const found = todoMap.value.get(idStr)
    return found ? `${found.title} (#${idStr})` : `任务 #${idStr}`
  }
  if (key === 'action') {
    const a = String(val)
    return JIRA_ACTION_LABELS[a] || a
  }
  if (key === 'request_matched' || key === 'title_matched') return val ? '匹配' : '网关未提供'
  if (key === 'resolution' && val === 'resubmit') return '确认未建单，已重新提交'
  if (key === 'resolution' && val === 'link') return '关联已有工单'
  if (key === 'sync_state') {
    const s = String(val)
    return SYNC_STATE_LABELS[s] || s
  }
  if (key === 'group_id') {
    if (objectType === 'SummaryPushRule') return String(val)
    if (objectType === 'Project' || objectType === 'ProjectGroup') {
      const gid = Number(val)
      if (!Number.isNaN(gid)) {
        const g = store.state.groups.find((item) => item.id === gid)
        return g ? g.name : `分组 #${gid}`
      }
    }
    return String(val)
  }
  if (key === 'project_id' || key === 'current_project_id') {
    return projectRefText(val)
  }
  if (key === 'meeting_id') {
    return meetingRefText(val)
  }
  if (key === 'milestone_id') {
    return `里程碑 #${String(val)}`
  }
  if (
    key === 'reporter' ||
    key === 'assignee' ||
    key === 'host' ||
    key === 'recorder' ||
    key === 'owner' ||
    key === 'author' ||
    key === 'updated_by'
  ) {
    return formatPersonValue(val)
  }
  if (key === 'followers' || key === 'attendees') {
    if (Array.isArray(val)) {
      if (!val.length) return '无'
      return val.map((u) => formatPersonValue(u)).join('、')
    }
    return String(val)
  }
  if (key === 'agenda' && Array.isArray(val)) {
    if (!val.length) return '空'
    const parts = val.map((item) => {
      if (isRecord(item) && item.project_id !== undefined) {
        const pid = String(item.project_id)
        const pName = projectMap.value.get(pid)?.name || `项目#${pid}`
        const mins = item.minutes !== undefined ? ` (${item.minutes}分钟)` : ''
        return `${pName}${mins}`
      }
      return typeof item === 'string' || typeof item === 'number' ? String(item) : JSON.stringify(item)
    })
    return parts.join('、')
  }
  if (key === 'source' && objectType === 'ProjectEvent') {
    return val === 'collected' ? '自动采集' : val === 'manual' ? '人工登记' : String(val)
  }
  if (key === 'entry') {
    if (val === 'intranet') return '内网统一登录'
    if (val === 'office_admin') return '办公网管理入口'
    return String(val)
  }
  if (
    key === 'scheduled_at' ||
    key === 'voided_at' ||
    key === 'occurred_at' ||
    key === 'archived_at' ||
    key === 'deleted_at' ||
    key === 'next_run_at' ||
    key === 'start_time' ||
    key === 'end_time' ||
    key === 'recovered_at'
  ) {
    return formatDateTime(String(val))
  }
  if (key === 'edition') {
    return val === 'execution' ? '执行版' : val === 'km' ? 'KM 版' : String(val)
  }
  if (key === 'revision') {
    return `v${String(val)}`
  }
  if (typeof val === 'boolean') return val ? '是' : '否'
  if (Array.isArray(val)) {
    if (!val.length) return '无'
    return val
      .map((item) =>
        typeof item === 'string' || typeof item === 'number' ? String(item) : JSON.stringify(item)
      )
      .join('、')
  }
  if (isRecord(val)) {
    try {
      return JSON.stringify(val)
    } catch {
      return String(val)
    }
  }
  return String(val)
}

function orderedKeysFor(objectType: string, keys: Iterable<string>): string[] {
  const unique = Array.from(new Set(keys))
  const pref = PREFERRED_FIELD_ORDER[objectType] || []
  const rank = new Map<string, number>(pref.map((k, idx) => [k, idx]))
  return unique.sort((a, b) => {
    const ra = rank.has(a) ? rank.get(a)! : 999
    const rb = rank.has(b) ? rank.get(b)! : 999
    if (ra !== rb) return ra - rb
    return a.localeCompare(b)
  })
}

function shouldSkipKey(objectType: string, key: string): boolean {
  if (IGNORED_DIFF_KEYS.has(key)) return true
  if (key === 'id' && objectType !== 'Person') return true
  return false
}

function buildStructuredDiff(entry: AuditEntry): StructuredDiff {
  const rawBefore = formatDiffPayload(entry.before)
  const rawAfter = formatDiffPayload(entry.after)
  const hasPayload = rawBefore !== '—' || rawAfter !== '—'
  const context: DiffFieldItem[] = []
  const changes: DiffFieldItem[] = []
  let note = ''

  const beforeObj = isRecord(entry.before) && Object.keys(entry.before).length > 0 ? entry.before : null
  const afterObj = isRecord(entry.after) && Object.keys(entry.after).length > 0 ? entry.after : null

  if (beforeObj && afterObj) {
    const allKeys = orderedKeysFor(entry.object_type, [
      ...Object.keys(beforeObj),
      ...Object.keys(afterObj)
    ])

    for (const key of allKeys) {
      if (shouldSkipKey(entry.object_type, key)) continue
      const bVal = beforeObj[key]
      const aVal = afterObj[key]

      // A verification records the evidence for a decision, not edits to the
      // original title, project, request ID or job ID.
      if (entry.action === 'jira_verify' && key !== 'sync_state' && key !== 'jira_key') {
        const value = aVal ?? bVal
        if (!isEmptyValue(value)) {
          const field: DiffFieldItem = {
            key, mode: 'context', beforeText: '',
            label: fieldLabelOf(entry.object_type, key),
            afterText: formatFieldValue(entry.object_type, key, value)
          }
          if (key === 'resolution') context.unshift(field)
          else context.push(field)
        }
        continue
      }

      // Preserve meeting_id context attached during live meeting todo updates
      if (
        key === 'meeting_id' &&
        !isEmptyValue(aVal) &&
        (isEmptyValue(bVal) || valuesEqual(bVal, aVal))
      ) {
        context.push({
          key,
          label: fieldLabelOf(entry.object_type, key),
          mode: 'context',
          beforeText: '',
          afterText: formatFieldValue(entry.object_type, key, aVal)
        })
        continue
      }

      // Preserve unchanged project_id / edition as context for Meeting report/conclusion/minutes_revise
      if (
        entry.object_type === 'Meeting' &&
        (key === 'project_id' || key === 'edition') &&
        valuesEqual(bVal, aVal) &&
        !isEmptyValue(aVal)
      ) {
        context.push({
          key,
          label: fieldLabelOf(entry.object_type, key),
          mode: 'context',
          beforeText: '',
          afterText: formatFieldValue(entry.object_type, key, aVal)
        })
        continue
      }

      if (!valuesEqual(bVal, aVal)) {
        changes.push({
          key,
          label: fieldLabelOf(entry.object_type, key),
          mode: 'change',
          beforeText: formatFieldValue(entry.object_type, key, bVal),
          afterText: formatFieldValue(entry.object_type, key, aVal)
        })
      }
    }
  } else if (afterObj) {
    const allKeys = orderedKeysFor(entry.object_type, Object.keys(afterObj))
    for (const key of allKeys) {
      if (shouldSkipKey(entry.object_type, key)) continue
      const aVal = afterObj[key]
      // Skip empty optional fields on creation / snapshot / jira_done for crisp display
      if (isEmptyValue(aVal) && key !== 'active' && key !== 'submitted') continue
      if ((entry.object_type === 'Meeting' && key === 'project_id') || key === 'meeting_id') {
        context.push({
          key,
          label: fieldLabelOf(entry.object_type, key),
          mode: 'context',
          beforeText: '',
          afterText: formatFieldValue(entry.object_type, key, aVal)
        })
        continue
      }
      changes.push({
        key,
        label: fieldLabelOf(entry.object_type, key),
        mode: 'added',
        beforeText: '',
        afterText: formatFieldValue(entry.object_type, key, aVal)
      })
    }
  } else if (beforeObj) {
    const allKeys = orderedKeysFor(entry.object_type, Object.keys(beforeObj))
    for (const key of allKeys) {
      if (shouldSkipKey(entry.object_type, key)) continue
      const bVal = beforeObj[key]
      if (isEmptyValue(bVal) && key !== 'active' && key !== 'submitted') continue
      changes.push({
        key,
        label: fieldLabelOf(entry.object_type, key),
        mode: 'removed',
        beforeText: formatFieldValue(entry.object_type, key, bVal),
        afterText: ''
      })
    }
  } else if (typeof entry.before === 'string' || typeof entry.after === 'string') {
    const bStr = typeof entry.before === 'string' ? entry.before.trim() : ''
    const aStr = typeof entry.after === 'string' ? entry.after.trim() : ''
    if (bStr && aStr && bStr !== aStr) {
      changes.push({
        key: '_raw',
        label: '变更内容',
        mode: 'change',
        beforeText: bStr,
        afterText: aStr
      })
    } else if (aStr) {
      changes.push({
        key: '_raw',
        label: '内容',
        mode: 'added',
        beforeText: '',
        afterText: aStr
      })
    } else if (bStr) {
      changes.push({
        key: '_raw',
        label: '原内容',
        mode: 'removed',
        beforeText: bStr,
        afterText: ''
      })
    }
  }

  if (!changes.length && !context.length) {
    if (entry.action === 'emergency_setup' || entry.action === 'emergency_reset') {
      note = actionMetaOf(entry.action).label
    } else if (entry.action === 'emergency_login') {
      note = '本地兜底账号登录系统'
    } else if (entry.action === 'jira_submit') {
      note = '提交待办至 Jira 同步队列'
    } else if (entry.action === 'jira_retry') {
      note = '重新排队同步 Jira'
    } else if (entry.action === 'export_execution') {
      note = '导出执行版会议纪要'
    } else if (entry.action === 'export_km') {
      note = '导出 KM 版会议纪要'
    } else if (hasPayload) {
      note = '无关键业务字段变化（可查看原始记录）'
    }
  }

  const searchPieces: string[] = [note, rawBefore, rawAfter]
  for (const item of [...context, ...changes]) {
    searchPieces.push(item.label, item.beforeText, item.afterText)
  }

  return {
    context,
    changes,
    note,
    rawBefore,
    rawAfter,
    hasPayload,
    searchText: searchPieces.filter(Boolean).join(' ').toLowerCase()
  }
}

function resolveObjectInfo(entry: AuditEntry): ObjectInfo {
  const id = entry.object_id || ''
  const t = entry.object_type
  const afterObj = isRecord(entry.after) ? entry.after : null
  const beforeObj = isRecord(entry.before) ? entry.before : null

  function liveProjectLink(pid: unknown, suffix = ''): string | null {
    if (pid === null || pid === undefined || pid === '') return null
    const idStr = String(pid)
    if (projectsLoaded.value && !projectMap.value.has(idStr)) return null
    return `/projects/${idStr}${suffix}`
  }

  if (t === 'Project' && id) {
    const p = projectMap.value.get(id)
    const fallbackName = String(afterObj?.name || beforeObj?.name || '').trim()
    const isDeleted = !p && (entry.action === 'delete' || projectsLoaded.value)
    return {
      text: p
        ? `${p.name} (#${id})`
        : fallbackName
          ? `${fallbackName} (#${id})`
          : `项目 #${id}`,
      to: p
        ? `/projects/${id}`
        : isDeleted
          ? store.canDeleteProject()
            ? '/archives'
            : null
          : `/projects/${id}`
    }
  }
  if (t === 'ProjectSummary' && id) {
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    const pName = String(afterObj?.project_name || beforeObj?.project_name || '').trim()
    const sd = String(afterObj?.start_date || beforeObj?.start_date || '').trim()
    const ed = String(afterObj?.end_date || beforeObj?.end_date || '').trim()
    const periodText = sd && ed ? ` ${sd}～${ed}` : ''
    const base =
      pName || (pid ? projectMap.value.get(String(pid))?.name || `项目 #${pid}` : '项目总结')
    return {
      text: `${base}${periodText} (#${id})`,
      to: liveProjectLink(pid, '?tab=summaries')
    }
  }
  if (t === 'ProjectNote' && id) {
    const title = String(afterObj?.title || beforeObj?.title || '').trim()
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    return {
      text: title ? `${title} (#${id})` : `项目留言板 #${id}`,
      to: liveProjectLink(pid, '?tab=board')
    }
  }
  if (t === 'Meeting' && id) {
    const m = meetingMap.value.get(id)
    const fallbackTitle = String(afterObj?.title || beforeObj?.title || '').trim()
    const isDeleted = entry.action === 'delete' || (!m && meetingsLoaded.value)
    return {
      text: m
        ? `${m.title} (#${id})`
        : fallbackTitle
          ? `${fallbackTitle} (#${id})`
          : `会议 #${id}`,
      to: isDeleted ? null : `/meetings/${id}`
    }
  }
  if (t === 'Todo' && id) {
    const td = todoMap.value.get(id)
    if (td) {
      return {
        text: `${td.title} (#${id})`,
        to: liveProjectLink(td.project_id, `?ms=${td.milestone_id}`)
      }
    }
    const fallbackTitle = String(afterObj?.title || beforeObj?.title || '').trim()
    const fallbackPid = afterObj?.project_id ?? beforeObj?.project_id
    const fallbackMid = afterObj?.milestone_id ?? beforeObj?.milestone_id
    return {
      text: fallbackTitle ? `${fallbackTitle} (#${id})` : `待办 #${id}`,
      to: fallbackPid
        ? liveProjectLink(fallbackPid, fallbackMid ? `?ms=${fallbackMid}` : '')
        : '/todos'
    }
  }
  if (t === 'ProjectEvent' && id) {
    const title = String(afterObj?.title || beforeObj?.title || '').trim()
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    return {
      text: title ? `${title} (#${id})` : `事件记录 #${id}`,
      to: liveProjectLink(pid)
    }
  }
  if (t === 'EventRemediation' && id) {
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    return {
      text: `事件整改 #${id}`,
      to: liveProjectLink(pid)
    }
  }
  if ((t === 'RemediationTask' || t === 'EventRemediationTask') && id) {
    const title = String(afterObj?.title || beforeObj?.title || '').trim()
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    return {
      text: title ? `${title} (#${id})` : `整改待办 #${id}`,
      to: liveProjectLink(pid)
    }
  }
  if (t === 'SummaryPushRule') {
    const name = String(afterObj?.name || beforeObj?.name || '').trim()
    return {
      text: name ? (id ? `${name} (#${id})` : name) : id ? `推送任务 #${id}` : '推送任务',
      to: store.canAccessPush.value ? '/push' : null
    }
  }
  if (t === 'ProjectGroup' && id) {
    const g = store.state.groups.find((x) => String(x.id) === id)
    const fallbackName = String(afterObj?.name || beforeObj?.name || '').trim()
    return {
      text: g
        ? `${g.name} (#${id})`
        : fallbackName
          ? `${fallbackName} (#${id})`
          : `分组 #${id}`,
      to: store.canManageGroups.value ? '/settings' : null
    }
  }
  if (t === 'Person') {
    const personTarget = entry.action === 'push_contact' && store.canAccessPush.value ? '/push' : '/settings'
    const payloadUsername = String(afterObj?.id || beforeObj?.id || '').trim()
    const payloadName = String(afterObj?.name || beforeObj?.name || '').trim()
    if (payloadUsername) {
      const byPayload = store.personOf(payloadUsername)
      const displayName = byPayload?.name || payloadName
      return {
        text:
          displayName && displayName !== payloadUsername
            ? `${displayName} (${payloadUsername})`
            : payloadUsername,
        to: personTarget
      }
    }
    if (['emergency_setup', 'emergency_reset', 'emergency_login'].includes(entry.action)) {
      return { text: '本地应急管理员 (admin)', to: '/settings' }
    }
    const byId = store.personOf(id)
    if (byId) {
      return { text: actorDisplay(byId.id), to: personTarget }
    }
    return {
      text: id ? `人员 #${id}` : '人员',
      to: personTarget
    }
  }
  if (t === 'Milestone' && id) {
    const title = String(afterObj?.title || beforeObj?.title || '').trim()
    const pid = afterObj?.project_id ?? beforeObj?.project_id
    return {
      text: title ? `${title} (#${id})` : `里程碑 #${id}`,
      to: liveProjectLink(pid, `?ms=${id}`)
    }
  }
  if (t === 'Session') {
    return {
      text: '系统会话',
      to: null
    }
  }
  if (t === 'AuditRetention' || t === 'AssistantSettings') {
    return { text: t === 'AuditRetention' ? '全站审计记录' : '全站工具助手', to: null }
  }
  return {
    text: id ? `${objectTypeLabelOf(t)} #${id}` : objectTypeLabelOf(t),
    to: null
  }
}

const diffMap = computed(() => {
  const map = new Map<number, StructuredDiff>()
  for (const entry of entries.value) {
    map.set(entry.id, buildStructuredDiff(entry))
  }
  return map
})

const objectInfoMap = computed(() => {
  const map = new Map<number, ObjectInfo>()
  for (const entry of entries.value) {
    map.set(entry.id, resolveObjectInfo(entry))
  }
  return map
})

function diffOf(entry: AuditEntry): StructuredDiff {
  return diffMap.value.get(entry.id) || buildStructuredDiff(entry)
}

function objectInfoOf(entry: AuditEntry): ObjectInfo {
  return objectInfoMap.value.get(entry.id) || resolveObjectInfo(entry)
}

const selectedDiff = computed(() => (selectedEntry.value ? diffOf(selectedEntry.value) : null))
const selectedObjectInfo = computed(() =>
  selectedEntry.value ? objectInfoOf(selectedEntry.value) : null
)

const availableActions = computed(() => {
  const set = new Set<string>(Object.keys(ACTION_META))
  for (const e of entries.value) {
    if (e.action) set.add(e.action)
  }
  return Array.from(set)
})

const availableObjectTypes = computed(() => {
  const set = new Set<string>(Object.keys(OBJECT_TYPE_LABELS))
  for (const e of entries.value) {
    if (e.object_type) set.add(e.object_type)
  }
  return Array.from(set)
})

const actorSuggestions = computed(() => {
  const map = new Map<string, string>()
  for (const p of store.selectableBusinessPeople.value) {
    map.set(p.id, p.name && p.name !== p.id ? `${p.name} (${p.id})` : p.id)
  }
  for (const e of entries.value) {
    if (!e.actor || map.has(e.actor)) continue
    if (store.isPickerHiddenPerson(e.actor)) continue
    // Exclude pending accounts from selector dropdown while keeping historical actors like jira-worker
    if (store.personOf(e.actor)?.role === 'pending') continue
    map.set(e.actor, actorDisplay(e.actor))
  }
  return Array.from(map.entries()).map(([id, label]) => ({ id, label }))
})

const hasActiveFilters = computed(() =>
  Boolean(
    actorQuery.value.trim() ||
      actionFilter.value ||
      objectTypeFilter.value ||
      resultFilter.value ||
      startDate.value ||
      endDate.value ||
      keyword.value.trim()
  )
)

const filteredEntries = computed(() => {
  const aq = actorQuery.value.trim().toLowerCase()
  const act = actionFilter.value
  const objT = objectTypeFilter.value
  const resF = resultFilter.value
  const sd = startDate.value
  const ed = endDate.value
  const kw = keyword.value.trim().toLowerCase()

  return entries.value.filter((e) => {
    if (act && e.action !== act) return false
    if (objT) {
      const matchedType =
        objT === 'RemediationTask'
          ? e.object_type === 'RemediationTask' || e.object_type === 'EventRemediationTask'
          : e.object_type === objT
      if (!matchedType) return false
    }
    if (resF) {
      const badge = entryResultBadge(e)
      const actualRes =
        e.result ||
        (badge.label === '失败'
          ? 'failed'
          : badge.label === '待同步'
            ? 'pending'
            : badge.label === '排队中'
              ? 'queued'
              : badge.label === '已跳过'
                ? 'skipped'
                : 'success')
      if (actualRes !== resF) return false
    }
    if (sd || ed) {
      const localDate = splitDateTime(e.at).date
      if (localDate !== '—') {
        if (sd && localDate < sd) return false
        if (ed && localDate > ed) return false
      }
    }

    if (aq) {
      const actorRaw = (e.actor || '').toLowerCase()
      const actorDisp = actorDisplay(e.actor).toLowerCase()
      if (!actorRaw.includes(aq) && !actorDisp.includes(aq)) return false
    }

    if (kw) {
      const objInfo = objectInfoOf(e).text.toLowerCase()
      const actLabel = actionMetaOf(e.action, e.object_type).label.toLowerCase()
      const typeLabel = objectTypeLabelOf(e.object_type).toLowerCase()
      const diffText = diffOf(e).searchText
      const hay = `${e.id} ${e.actor} ${actorDisplay(e.actor)} ${e.action} ${actLabel} ${e.object_type} ${typeLabel} ${e.object_id} ${objInfo} ${diffText}`.toLowerCase()
      if (!hay.includes(kw)) return false
    }

    return true
  })
})

watch([actorQuery, actionFilter, objectTypeFilter, resultFilter, startDate, endDate, keyword], () => {
  currentPage.value = 1
})

const totalPages = computed(() =>
  Math.max(1, Math.ceil(filteredEntries.value.length / pageSize))
)

watch(totalPages, (max) => {
  if (currentPage.value > max) currentPage.value = max
  if (currentPage.value < 1) currentPage.value = 1
})

const pagedEntries = computed(() => {
  const page = Math.min(Math.max(1, currentPage.value), totalPages.value)
  const start = (page - 1) * pageSize
  return filteredEntries.value.slice(start, start + pageSize)
})

const visiblePageNumbers = computed(() => {
  const total = totalPages.value
  const cur = currentPage.value
  const pages: number[] = []
  const start = Math.max(1, cur - 2)
  const end = Math.min(total, start + 4)
  for (let i = Math.max(1, end - 4); i <= end; i++) {
    pages.push(i)
  }
  return pages
})

function buildCurrentServerQuery(): AuditServerQuery {
  const trimmedActor = actorQuery.value.trim()
  let exactActor = trimmedActor
    ? actorSuggestions.value.find((a) => a.id === trimmedActor)?.id ||
      store.state.people.find((p) => p.id === trimmedActor)?.id
    : undefined
  if (trimmedActor && !exactActor) {
    const lower = trimmedActor.toLowerCase()
    const byName = store.state.people.filter((p) => (p.name || '').trim().toLowerCase() === lower)
    if (byName.length === 1) {
      exactActor = byName[0]!.id
    }
  }
  return {
    actor: exactActor || undefined,
    action: actionFilter.value || undefined,
    object_type: objectTypeFilter.value || undefined,
    result: resultFilter.value || undefined,
    start_date: startDate.value || undefined,
    end_date: endDate.value || undefined
  }
}

const hasUnappliedServerFilters = computed(() => {
  const current = buildCurrentServerQuery()
  const applied = appliedServerQuery.value
  return (
    current.actor !== applied.actor ||
    current.action !== applied.action ||
    current.object_type !== applied.object_type ||
    current.result !== applied.result ||
    current.start_date !== applied.start_date ||
    current.end_date !== applied.end_date
  )
})

async function resetFilters() {
  actorQuery.value = ''
  actionFilter.value = ''
  objectTypeFilter.value = ''
  resultFilter.value = ''
  startDate.value = ''
  endDate.value = ''
  keyword.value = ''
  currentPage.value = 1
  await loadAudit()
}

async function loadAudit() {
  const request = ++auditRequest
  loading.value = true
  loadingOlder.value = false
  try {
    const query = buildCurrentServerQuery()
    const [auditRes, projRes, mtgRes, todoRes] = await Promise.allSettled([
      api.listAudit({ ...query, limit: auditBatchSize + 1 }),
      api.listProjects('navigation'),
      api.listMeetings('navigation'),
      api.listTodos(undefined, 'navigation')
    ])
    if (request !== auditRequest) return
    if (auditRes.status === 'rejected') {
      throw auditRes.reason
    }
    appliedServerQuery.value = query
    hasOlder.value = auditRes.value.length > auditBatchSize
    entries.value = auditRes.value.slice(0, auditBatchSize)
    if (projRes.status === 'fulfilled' && Array.isArray(projRes.value)) {
      projects.value = projRes.value
      projectsLoaded.value = true
    }
    if (mtgRes.status === 'fulfilled' && Array.isArray(mtgRes.value)) {
      meetings.value = mtgRes.value
      meetingsLoaded.value = true
    }
    if (todoRes.status === 'fulfilled' && Array.isArray(todoRes.value)) {
      todos.value = todoRes.value
    }
  } catch (err) {
    if (request === auditRequest) store.notifyError(err, '加载审计日志失败')
  } finally {
    if (request === auditRequest) loading.value = false
  }
}

async function loadOlder() {
  if (loading.value || loadingOlder.value || !hasOlder.value) return
  if (hasUnappliedServerFilters.value) {
    await loadAudit()
    return
  }
  if (!entries.value.length) return
  const request = auditRequest
  loadingOlder.value = true
  try {
    const beforeId = entries.value[entries.value.length - 1]!.id
    const oldCount = filteredEntries.value.length
    const batch = await api.listAudit({
      ...appliedServerQuery.value,
      before_id: beforeId,
      limit: auditBatchSize + 1
    })
    if (request !== auditRequest) return
    hasOlder.value = batch.length > auditBatchSize
    entries.value.push(...batch.slice(0, auditBatchSize))
    if (filteredEntries.value.length > oldCount) currentPage.value = Math.floor(oldCount / pageSize) + 1
  } catch (err) {
    if (request === auditRequest) store.notifyError(err, '读取更早的审计记录失败')
  } finally {
    if (request === auditRequest) loadingOlder.value = false
  }
}

function retentionChanged() {
  selectedEntry.value = null
  entries.value = []
  currentPage.value = 1
  void loadAudit()
}

onMounted(() => {
  loadAudit()
})
</script>

<template>
  <div>
    <div class="page-hd audit-page-hd">
      <div class="audit-title-wrap">
        <h1 class="t-h1">审计日志</h1>
        <span class="tag tag-outline">记录只读</span>
      </div>
      <AuditRetentionControl @changed="retentionChanged" />
    </div>

    <div class="filter-bar audit-filter-bar">
      <input
        v-model="actorQuery"
        type="text"
        list="audit-actor-list"
        class="input audit-input-actor"
        placeholder="操作人姓名或账号"
      />
      <datalist id="audit-actor-list">
        <option v-for="a in actorSuggestions" :key="a.id" :value="a.id">
          {{ a.label }}
        </option>
      </datalist>

      <select v-model="actionFilter" class="select audit-select-action" aria-label="动作类型">
        <option value="">全部动作类型</option>
        <option v-for="act in availableActions" :key="act" :value="act">
          {{ actionOptionLabel(act) }}
        </option>
      </select>

      <select v-model="objectTypeFilter" class="select audit-select-type" aria-label="对象类型">
        <option value="">全部对象类型</option>
        <option v-for="ot in availableObjectTypes" :key="ot" :value="ot">
          {{ objectTypeLabelOf(ot) }}
        </option>
      </select>

      <select v-model="resultFilter" class="select audit-select-result" aria-label="结果状态">
        <option value="">全部结果</option>
        <option value="success">成功</option>
        <option value="failed">失败</option>
        <option value="pending">待同步</option>
        <option value="queued">排队中</option>
        <option value="skipped">已跳过</option>
      </select>

      <div class="audit-date-range">
        <ConfirmedDateTime
          v-model="startDate"
          type="date"
          class="input audit-input-date"
          aria-label="开始日期"
        />
        <span class="t-3">~</span>
        <ConfirmedDateTime
          v-model="endDate"
          type="date"
          class="input audit-input-date"
          aria-label="结束日期"
        />
      </div>

      <input
        v-model="keyword"
        type="text"
        class="input audit-input-kw"
        placeholder="关键词（对象/字段/变更值）"
      />

      <div class="audit-filter-actions">
        <button type="button" class="btn btn-primary" :disabled="loading" @click="loadAudit">
          查询
        </button>
        <button type="button" class="btn" :disabled="loading" @click="resetFilters">重置</button>
      </div>
    </div>

    <div class="panel" style="padding: 0; overflow: hidden">
      <div v-if="loading" style="padding: var(--sp-5)">
        <div class="skeleton" style="width: 80%" />
        <div class="skeleton" style="width: 65%" />
        <div class="skeleton" style="width: 72%; margin-bottom: 0" />
      </div>

      <div v-else-if="pagedEntries.length > 0" class="table-wrap">
        <ResponsiveTable :stack-below="800" class="audit-table">
          <colgroup>
            <col class="col-time" />
            <col class="col-actor" />
            <col class="col-action" />
            <col class="col-object" />
            <col class="col-diff" />
            <col class="col-result" />
            <col class="col-detail" />
          </colgroup>
          <thead>
            <tr>
              <th>时间</th>
              <th>操作人</th>
              <th>动作类型</th>
              <th>操作对象</th>
              <th data-full>变更摘要</th>
              <th>结果</th>
              <th class="col-op">详情</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in pagedEntries"
              :key="row.id"
              :class="{ 'row-emergency': row.action === 'emergency_login' }"
            >
              <td class="t-time" :title="splitDateTime(row.at).full">
                <div>{{ splitDateTime(row.at).date }}</div>
                <div v-if="splitDateTime(row.at).time" class="t-xs t-3">
                  {{ splitDateTime(row.at).time }}
                </div>
              </td>
              <td :title="actorParts(row.actor).full">
                <div class="cell-primary ellipsis">{{ actorParts(row.actor).primary }}</div>
                <div v-if="actorParts(row.actor).secondary" class="t-xs t-3 ellipsis t-num">
                  {{ actorParts(row.actor).secondary }}
                </div>
              </td>
              <td>
                <span class="tag" :class="actionMetaOf(row.action, row.object_type).cls">
                  {{ actionMetaOf(row.action, row.object_type).label }}
                </span>
              </td>
              <td :title="`${objectTypeLabelOf(row.object_type)} · ${objectInfoOf(row).text}`">
                <div class="t-xs t-3 ellipsis">{{ objectTypeLabelOf(row.object_type) }}</div>
                <RouterLink
                  v-if="objectInfoOf(row).to"
                  :to="objectInfoOf(row).to!"
                  class="link cell-obj-link ellipsis"
                >
                  {{ objectInfoOf(row).text }}
                </RouterLink>
                <div v-else class="t-1 ellipsis">{{ objectInfoOf(row).text }}</div>
              </td>
              <td>
                <div
                  class="diff-summary"
                  role="button"
                  tabindex="0"
                  @click="selectedEntry = row"
                  @keydown.enter="selectedEntry = row"
                >
                  <div
                    v-for="ctx in diffOf(row).context.slice(0, 1)"
                    :key="`ctx-${ctx.key}`"
                    class="diff-ctx-line ellipsis"
                    :title="`${ctx.label}：${ctx.afterText}`"
                  >
                    <span class="t-3">{{ ctx.label }}：</span>
                    <span>{{ truncateText(ctx.afterText, 30) }}</span>
                  </div>

                  <template v-if="diffOf(row).changes.length > 0">
                    <div
                      v-for="item in diffOf(row).changes.slice(0, 2)"
                      :key="item.key"
                      class="diff-line"
                      :title="
                        item.mode === 'change'
                          ? `${item.label}：${item.beforeText} → ${item.afterText}`
                          : `${item.label}：${item.afterText || item.beforeText}`
                      "
                    >
                      <span class="diff-field">{{ item.label }}：</span>
                      <template v-if="item.mode === 'change'">
                        <span class="diff-before">{{ truncateText(item.beforeText, 20) }}</span>
                        <span class="diff-arrow">→</span>
                        <span class="diff-after">{{ truncateText(item.afterText, 24) }}</span>
                      </template>
                      <template v-else-if="item.mode === 'added'">
                        <span class="diff-after">{{ truncateText(item.afterText, 34) }}</span>
                      </template>
                      <template v-else>
                        <span class="diff-removed">{{ truncateText(item.beforeText, 34) }}</span>
                      </template>
                    </div>
                    <span
                      v-if="diffOf(row).changes.length > 2"
                      class="diff-more t-xs"
                    >
                      +{{ diffOf(row).changes.length - 2 }} 项变更
                    </span>
                  </template>

                  <div v-else-if="diffOf(row).note" class="t-xs t-2 ellipsis">
                    {{ diffOf(row).note }}
                  </div>
                  <div v-else class="t-3">—</div>
                </div>
              </td>
              <td>
                <span class="tag" :class="entryResultBadge(row).cls">
                  {{ entryResultBadge(row).label }}
                </span>
              </td>
              <td class="col-op">
                <button
                  type="button"
                  class="btn btn-text btn-sm"
                  @click="selectedEntry = row"
                >
                  {{ diffOf(row).hasPayload ? '前后值' : '查看' }}
                </button>
              </td>
            </tr>
          </tbody>
        </ResponsiveTable>
      </div>

      <div v-else class="empty">
        <p>{{ hasActiveFilters ? '当前筛选条件下暂无审计记录' : '暂无审计记录' }}</p>
        <button v-if="hasActiveFilters" type="button" class="btn btn-sm" @click="resetFilters">
          重置筛选
        </button>
      </div>
    </div>

    <div v-if="!loading && filteredEntries.length > 0" class="pagination">
      <span style="margin-right: var(--sp-2)">
        {{ hasOlder ? '已加载范围内' : '共' }} <b class="t-num">{{ filteredEntries.length }}</b> 条记录 · 第
        <b class="t-num">{{ currentPage }}</b> / <b class="t-num">{{ totalPages }}</b> 页
      </span>
      <button
        type="button"
        class="pg"
        :disabled="currentPage <= 1"
        @click="currentPage = Math.max(1, currentPage - 1)"
      >
        ‹
      </button>
      <button
        v-for="p in visiblePageNumbers"
        :key="p"
        type="button"
        class="pg t-num"
        :class="{ active: p === currentPage }"
        @click="currentPage = p"
      >
        {{ p }}
      </button>
      <button
        type="button"
        class="pg"
        :disabled="currentPage >= totalPages"
        @click="currentPage = Math.min(totalPages, currentPage + 1)"
      >
        ›
      </button>
    </div>

    <button v-if="!loading && hasOlder" type="button" class="btn mt-3" :disabled="loadingOlder" @click="loadOlder">
      {{ loadingOlder ? '读取中…' : hasUnappliedServerFilters ? '按新条件查询' : '加载更早记录' }}
    </button>

    <!-- 记录详情弹窗（结构化前后对比 + 原始记录） -->
    <AppModal
      :open="Boolean(selectedEntry)"
      title="审计记录详情"
      width="680px"
      @close="selectedEntry = null"
    >
      <template v-if="selectedEntry && selectedDiff && selectedObjectInfo">
        <div class="meta-grid">
          <div class="meta-item">
            <span class="meta-label">记录编号</span>
            <span class="meta-val t-num">#{{ selectedEntry.id }}</span>
          </div>
          <div class="meta-item">
            <span class="meta-label">操作时间</span>
            <span class="meta-val t-num">{{ formatDateTime(selectedEntry.at) }}</span>
          </div>
          <div class="meta-item">
            <span class="meta-label">操作人</span>
            <span class="meta-val">{{ actorDisplay(selectedEntry.actor) }}</span>
          </div>
          <div class="meta-item">
            <span class="meta-label">结果状态</span>
            <span class="meta-val">
              <span class="tag" :class="entryResultBadge(selectedEntry).cls">
                {{ entryResultBadge(selectedEntry).label }}
              </span>
            </span>
          </div>
          <div class="meta-item">
            <span class="meta-label">动作类型</span>
            <span class="meta-val">
              <span
                class="tag"
                :class="actionMetaOf(selectedEntry.action, selectedEntry.object_type).cls"
              >
                {{ actionMetaOf(selectedEntry.action, selectedEntry.object_type).label }}
              </span>
            </span>
          </div>
          <div class="meta-item">
            <span class="meta-label">操作对象</span>
            <span class="meta-val">
              <span>{{ objectTypeLabelOf(selectedEntry.object_type) }} · {{ selectedObjectInfo.text }}</span>
            </span>
          </div>
        </div>

        <div class="detail-section">
          <div class="detail-section-hd">
            <span>变更明细</span>
            <span v-if="selectedDiff.changes.length > 0" class="t-xs t-3">
              共 {{ selectedDiff.changes.length }} 项
            </span>
          </div>

          <div v-if="selectedDiff.context.length > 0" class="detail-context">
            <div v-for="ctx in selectedDiff.context" :key="`dctx-${ctx.key}`" class="t-sm">
              <span class="t-3">{{ ctx.label }}：</span>
              <span class="t-1">{{ ctx.afterText }}</span>
            </div>
          </div>

          <div v-if="selectedDiff.changes.length > 0" class="diff-list">
            <div v-for="item in selectedDiff.changes" :key="`d-${item.key}`" class="diff-list-row">
              <div class="diff-list-field">{{ item.label }}</div>
              <div class="diff-list-values">
                <template v-if="item.mode === 'change'">
                  <div class="diff-pill diff-pill-before">
                    <span class="diff-pill-tag">修改前</span>
                    <span class="diff-pill-text">{{ item.beforeText }}</span>
                  </div>
                  <span class="diff-list-arrow">→</span>
                  <div class="diff-pill diff-pill-after">
                    <span class="diff-pill-tag">修改后</span>
                    <span class="diff-pill-text">{{ item.afterText }}</span>
                  </div>
                </template>
                <template v-else-if="item.mode === 'added'">
                  <div class="diff-pill diff-pill-after">
                    <span class="diff-pill-tag">记录值</span>
                    <span class="diff-pill-text">{{ item.afterText }}</span>
                  </div>
                </template>
                <template v-else>
                  <div class="diff-pill diff-pill-before">
                    <span class="diff-pill-tag">删除前</span>
                    <span class="diff-pill-text">{{ item.beforeText }}</span>
                  </div>
                </template>
              </div>
            </div>
          </div>

          <div v-else class="detail-empty t-sm t-2">
            {{ selectedDiff.note || '本次记录无字段级前后值对比' }}
          </div>
        </div>

        <details
          v-if="selectedDiff.hasPayload"
          :key="`raw-${selectedEntry.id}`"
          class="raw-details"
        >
          <summary class="raw-summary">查看原始数据</summary>
          <div class="raw-grid">
            <div>
              <div class="t-xs t-3 mb-2">变更前</div>
              <pre class="diff-box">{{ selectedDiff.rawBefore }}</pre>
            </div>
            <div>
              <div class="t-xs t-3 mb-2">变更后</div>
              <pre class="diff-box">{{ selectedDiff.rawAfter }}</pre>
            </div>
          </div>
        </details>
      </template>
      <template #footer>
        <RouterLink
          v-if="selectedEntry && selectedObjectInfo?.to"
          :to="selectedObjectInfo.to"
          class="btn btn-primary"
          @click="selectedEntry = null"
        >
          前往对应页面
        </RouterLink>
        <button type="button" class="btn" @click="selectedEntry = null">关闭</button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.audit-page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.audit-title-wrap {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.audit-filter-bar {
  gap: var(--sp-2);
}

.audit-filter-bar .audit-input-actor {
  width: clamp(160px, 12em, 230px);
}

.audit-filter-bar .audit-select-action {
  width: clamp(150px, 11.5em, 220px);
}

.audit-filter-bar .audit-select-type {
  width: clamp(132px, 9.8em, 190px);
}

.audit-filter-bar .audit-select-result {
  width: clamp(114px, 8.5em, 165px);
}

.audit-filter-bar :deep(.audit-input-date) {
  width: clamp(138px, 10.5em, 195px);
}

.audit-filter-bar .audit-input-kw {
  width: clamp(185px, 14em, 280px);
}

.audit-date-range {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
}

.audit-filter-actions {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}

.audit-table {
  table-layout: fixed;
  width: 100%;
  min-width: 780px;
}

.audit-table .col-time {
  width: clamp(100px, 7.6em, 148px);
}

.audit-table .col-actor {
  width: clamp(116px, 9em, 175px);
}

.audit-table .col-action {
  width: clamp(128px, 10em, 192px);
}

.audit-table .col-object {
  width: 18%;
}

.audit-table .col-diff {
  width: auto;
}

.audit-table .col-result {
  width: clamp(76px, 5.8em, 115px);
}

.audit-table .col-detail {
  width: clamp(74px, 5.6em, 112px);
}

.audit-table th,
.audit-table td {
  padding: 10px 8px;
  vertical-align: middle;
}

.audit-table td {
  font-size: var(--fs-sm);
  line-height: 1.4;
}

.audit-table tr.row-emergency td:first-child {
  box-shadow: inset 3px 0 0 var(--warning);
}

.audit-table tr.row-emergency {
  background: var(--warning-bg);
}

.audit-table tr.row-emergency:hover {
  background: var(--warning-bg);
}

.tag-emergency {
  border: 1px solid var(--warning-border);
  font-weight: 600;
}

.t-time {
  font-family: var(--font-num);
  color: var(--text-2);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.cell-primary {
  color: var(--text-1);
  font-weight: 500;
}

.cell-obj-link {
  display: block;
  margin-right: 0;
}

.diff-summary {
  display: flex;
  flex-direction: column;
  gap: 3px;
  cursor: pointer;
  min-width: 0;
}

.diff-summary:hover .diff-field {
  color: var(--primary);
}

.diff-ctx-line {
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.diff-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 3px;
  font-size: var(--fs-xs);
  line-height: 1.45;
  word-break: break-word;
}

.diff-field {
  color: var(--text-2);
  font-weight: 500;
  flex-shrink: 0;
}

.diff-before {
  color: var(--text-3);
  text-decoration: line-through;
}

.diff-arrow {
  color: var(--text-3);
  margin: 0 1px;
}

.diff-after {
  color: var(--text-1);
  font-weight: 500;
}

.diff-removed {
  color: var(--warning-text);
}

.diff-more {
  color: var(--primary);
  align-self: flex-start;
}

.meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3) var(--sp-4);
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  margin-bottom: var(--sp-4);
}

.meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.meta-label {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.meta-val {
  font-size: var(--fs-sm);
  color: var(--text-1);
  word-break: break-word;
}

.detail-section {
  margin-bottom: var(--sp-4);
}

.detail-section-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  margin-bottom: var(--sp-2);
}

.detail-context {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--info-bg);
  margin-bottom: var(--sp-2);
}

.diff-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.diff-list-row {
  display: grid;
  grid-template-columns: clamp(96px, 7.5em, 150px) minmax(0, 1fr);
  gap: var(--sp-2);
  align-items: start;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
}

.diff-list-field {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  padding-top: 3px;
  word-break: break-word;
}

.diff-list-values {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: var(--sp-2);
  min-width: 0;
}

.diff-list-arrow {
  color: var(--text-3);
  font-size: var(--fs-sm);
  padding-top: 2px;
  flex-shrink: 0;
}

.diff-pill {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  max-width: 100%;
  word-break: break-word;
  white-space: pre-wrap;
}

.diff-pill-before {
  background: var(--bg-page);
  border: 1px solid var(--border);
  color: var(--text-2);
}

.diff-pill-after {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--text-1);
}

.diff-pill-tag {
  font-size: calc(var(--fs-xs) * 0.92);
  color: var(--text-3);
}

.diff-pill-text {
  line-height: 1.45;
}

.detail-empty {
  padding: var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}

.raw-details {
  border-top: 1px solid var(--border-2);
  padding-top: var(--sp-3);
}

.raw-summary {
  cursor: pointer;
  font-size: var(--fs-xs);
  color: var(--text-2);
  user-select: none;
}

.raw-summary:hover {
  color: var(--primary);
}

.raw-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
  margin-top: var(--sp-2);
}

.diff-box {
  margin: 0;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border);
  font-family: var(--font-num);
  font-size: var(--fs-xs);
  color: var(--text-1);
  max-height: clamp(180px, 24dvh, 320px);
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.pagination button.pg[disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (max-width: 768px) {
  .meta-grid,
  .raw-grid {
    grid-template-columns: 1fr;
  }
}
</style>
