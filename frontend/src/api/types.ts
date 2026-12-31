export type SystemRole = 'admin' | 'sre' | 'member' | 'pending' | 'leader'
export type BusinessRole = 'sre' | 'member'
export type AuthMode = 'local' | 'ad' | 'mixed'

export interface Person {
  id: string // username
  name: string
  role: SystemRole
  active: boolean
  dept?: string
  email?: string
  mobile?: string
  jira_account?: string
  jira_sdk_account?: string
}

export interface PeopleImportRow {
  row: number
  id: string
  name: string
  role: string
  dept: string
  email: string
  mobile?: string
  action: 'create' | 'update'
  error: string
}

export interface PeopleImportResult {
  rows: PeopleImportRow[]
  created: number
  updated: number
  errors: number
  preview_key?: string
  count?: number
  error?: string
}

export type GroupKind = 'standard' | 'events'

export interface Group {
  id: number
  name: string
  order: number
  active: boolean
  kind?: GroupKind
}

export interface StatsSummary {
  total: number
  open: number
  done: number
  overdue: number
  blocked: number
}

export type ProjectStatus = 'not_started' | 'active' | 'completed' | 'paused'

export interface Milestone {
  id: number
  project_id: number
  title: string
  description: string
  assignee: string | null
  order: number
  start_date: string | null
  end_date: string | null
  version: number
  stats?: StatsSummary
}

export type TodoPriority = 'urgent' | 'high' | 'medium' | 'low'
export type TodoStatus = 'open' | 'doing' | 'done'
export type TodoScope = 'mine' | 'team'
export type JiraSyncState =
  | 'unlinked'
  | 'queued'
  | 'running'
  | 'synced'
  | 'failed'
  | 'uncertain'
  | string

export interface Todo {
  id: number
  milestone_id: number
  project_id: number
  title: string
  description: string
  progress?: string
  outcome?: string
  impact?: string
  next_steps?: string
  assignee: string
  assignee_name?: string
  start_date: string | null
  end_date: string | null
  created_at?: string | null
  completed_at: string | null
  status: TodoStatus
  priority: TodoPriority
  block_reason: string
  overdue: boolean
  version: number
  jira_key: string | null
  jira_status: string
  jira_gateway?: boolean
  jira_request_id?: string
  jira_assignee_account?: string
  jira_assignee_name?: string
  sync_state: JiraSyncState
  sync_error: string
}

export type JiraTodo = Pick<Todo,
  'id' | 'project_id' | 'title' | 'priority' | 'assignee' | 'start_date' | 'end_date' |
  'jira_key' | 'jira_status' | 'jira_gateway' | 'jira_assignee_account' | 'jira_assignee_name' |
  'sync_state' | 'sync_error'
> & { description?: string; system?: string }

export type JiraStatusRecord = Pick<Todo, 'id' | 'jira_key' | 'jira_status' | 'sync_state' | 'sync_error'>

export interface TodoListQuery {
  include_verification?: boolean
  date_by?: DateFilterBy
  date_from?: string
  date_to?: string
  others_only?: boolean
  project_id?: number
  scope?: TodoScope
  status?: TodoStatus | string
  assignee?: string
  priority?: TodoPriority | string
  q?: string
  overdue?: 1 | boolean
  blocked?: 1 | boolean
  include_done?: 1 | boolean
}

export type TodoImportScope = { project_id: number; meeting_id?: number }

export interface TodoImportPreviewRow {
  row: number
  title: string
  errors: string[]
  project_name?: string
  milestone_title?: string
  assignee?: string
  priority?: string
  start_date?: string | null
  end_date?: string | null
  [k: string]: unknown
}

export interface TodoImportResult {
  rows: TodoImportPreviewRow[]
  valid: boolean
  preview_key?: string
  created?: number
}

export interface Project {
  id: number
  name: string
  group_id: number | null
  group_kind?: GroupKind
  event_system_ids?: string[]
  event_count?: number
  last_event_at?: string | null
  last_occurred_at?: string | null
  archived_at?: string | null
  deleted?: boolean
  deleted_at?: string | null
  reporter: string
  reporter_name?: string
  followers: string[]
  status: ProjectStatus
  start_date: string | null
  end_date: string | null
  risk: string
  sprint_active?: boolean
  sprint_target_date?: string | null
  sprint_scope?: SprintScope
  version: number
  health?: ProjectHealthLevel
  health_reasons?: string[]
  days_since_update?: number | null
  milestones?: Milestone[]
  todos?: Todo[]
  stats?: StatsSummary
}

export interface ProjectListItem extends Project {
  jira_pending_count?: number
  jira_pending_todo_id?: number
  milestone_titles: string[]
  stats: StatsSummary
}

export type ProjectEventSource = 'manual' | 'collected'

export interface ProjectEvent {
  id: number
  project_id: number
  title: string
  description: string
  detail_url: string
  recorder: string
  recorder_name: string
  updated_at: string
  version: number
  occurred_at?: string | null
  source?: ProjectEventSource
  jira_key?: string | null
  /** 事件实际所属系统（与采集范围 system_ids 区分） */
  system?: string
  system_ids?: string[]
  level?: string
  affected_service?: string
  handle_process?: string
  event_reason_type?: string
}

export type EventRemediationPlanType = 'short' | 'long'

export type IncidentReportStage = 'draft' | 'sre_approved' | 'ai_checked' | 'published'

export interface IncidentTimelineEntry {
  time: string
  actor: string
  action: string
}

export interface IncidentPlanItem {
  title: string
  assignee: string
  assignee_name?: string
  start_date: string
  end_date: string
  priority: TodoPriority
  jira_key?: string
  task_id?: number | null
  sync_state?: string
  jira_status?: string
}

export interface IncidentReportData {
  scenario: string
  conclusion: string
  handling: string
  short_plan: string
  long_plan: string
  short_plan_items?: IncidentPlanItem[]
  long_plan_items?: IncidentPlanItem[]
  impact_scope: string
  timeline: IncidentTimelineEntry[]
  analysis_path: string
  generated_by?: 'ai' | 'template' | 'manual'
  generated_at?: string | null
  model_label?: string
  notice?: string
  sre_reviewed_by?: string
  sre_reviewed_by_name?: string
  sre_reviewed_at?: string | null
  sre_review_note?: string
}

export type IncidentQualityAnswer = boolean | 'na'

export interface IncidentQualityItem {
  key: string
  index: number
  label: string
  answer: IncidentQualityAnswer
  passed: boolean
  reason: string
  suggestion?: string
}

export interface IncidentQualityReview {
  status?: 'pending' | 'passed' | 'failed'
  passed?: boolean
  score?: number
  max_score?: number
  na_count?: number
  checked_at?: string | null
  checked_by?: 'ai' | 'rule_engine' | 'manual'
  model_label?: string
  manually_adjusted?: boolean
  adjusted_by?: string
  adjusted_by_name?: string
  adjusted_at?: string | null
  summary?: string
  extra_issues?: string[]
  items?: IncidentQualityItem[]
}

export interface IncidentGroupReviewEntry {
  decision: 'approve' | 'reject'
  reviewer: string
  reviewer_name: string
  reviewed_at: string
  participants: string[]
  comment: string
}

export interface IncidentGroupReview {
  status?: 'pending' | 'approved' | 'rejected'
  decision?: 'approve' | 'reject'
  reviewer?: string
  reviewer_name?: string
  reviewed_at?: string | null
  participants?: string[]
  comment?: string
  history?: IncidentGroupReviewEntry[]
}

export interface IncidentAiTaskDraft {
  plan_index?: number
  plan: EventRemediationPlanType
  title: string
  assignee: string
  priority: TodoPriority
  start_date?: string | null
  due_date: string | null
  create_jira: boolean
  rationale?: string
}

export interface IncidentBatchTaskItem extends Omit<IncidentAiTaskDraft, 'rationale'> {
  jira_options?: JiraCreateOptions
}

export interface IncidentAiTasksResponse {
  tasks: IncidentAiTaskDraft[]
  generated_by: 'ai' | 'template'
  model_label?: string
  notice?: string
}

export interface IncidentBatchTasksResponse {
  created: number
  jira_queued: number
  jira_skipped: Array<{ task_id: number; title: string; reason: string }>
  jira_gateway: boolean
  jira_create_configured: boolean
  detail: EventRemediationDetail
}

export interface IncidentPlanItemTaskResponse {
  task: EventRemediationTask
  jira_queued: boolean
  jira_bound: boolean
  jira_skipped_reason: string
  jira_gateway: boolean
  jira_create_configured?: boolean
  detail: EventRemediationDetail
}

export type EventArchiveStatus = 'active' | 'archived'

export interface EventRemediationListItem extends ProjectEvent {
  owner: string
  owner_name: string
  total: number
  done: number
  overdue: number
  project_count: number
  short_total?: number
  short_done?: number
  long_total?: number
  long_done?: number
  report_stage?: IncidentReportStage
  quality_status?: 'pending' | 'passed' | 'failed'
  quality_passed?: boolean
  report_published_at?: string | null
  archived_at?: string | null
  event_status?: EventArchiveStatus
}

export interface EventRemediationProjectRef {
  id: number
  name: string
  event_id: number
}

export interface EventRemediationTask extends Omit<JiraTodo, 'project_id'> {
  can_create_jira: boolean
  id: number
  version: number
  plan: EventRemediationPlanType
  title: string
  assignee: string
  assignee_name: string
  priority: TodoPriority
  due_date: string | null
  created_at?: string | null
  completed_at?: string | null
  block_reason: string
  done: boolean
  can_toggle: boolean
  system?: string
}

export interface EventRemediationDetail {
  event: ProjectEvent
  version: number
  owner: string
  owner_name: string
  short_plan: string
  long_plan: string
  can_manage: boolean
  can_group_review?: boolean
  jira_gateway?: boolean
  jira_create_configured?: boolean
  report_stage?: IncidentReportStage
  report_data?: IncidentReportData
  quality_review?: IncidentQualityReview
  sre_group_review?: IncidentGroupReview
  report_published_at?: string | null
  archived_at?: string | null
  event_status?: EventArchiveStatus
  projects: EventRemediationProjectRef[]
  tasks: EventRemediationTask[]
}

export interface ProjectSummary {
  id: number
  project_id: number
  project_name: string
  start_date: string
  end_date: string
  progress: string
  risk: string
  plans?: string
  version: number
  updated_at?: string
  created_by?: string
  created_by_name?: string
}

export interface ProjectSummaryOverview {
  as_of?: string
  warnings?: string[]
  created: number
  completed: number
  open: number
  blocked: number
  overdue: number
  events: number
  carry?: number
  involved?: number
  future?: number
  fixes?: number
  reopened?: number
  unverified?: number
}

export type ProjectNoteCategory =
  | 'architecture'
  | 'release'
  | 'troubleshooting'
  | 'onboarding'
  | 'other'

export interface ProjectNoteAttachment {
  id: number
  filename: string
  content_type: string
  size: number
  is_image: boolean
  uploader: string
  uploader_name: string
  created_at: string
}

export interface ProjectNote {
  id: number
  project_id: number
  project_name?: string
  title: string
  category: ProjectNoteCategory
  content: string
  pinned: boolean
  favorite?: boolean
  tags?: string[]
  event_ids?: number[]
  remediation_ids?: number[]
  jira_keys?: string[]
  events?: Array<{ id: number; title: string; occurred_at?: string | null }>
  remediations?: Array<{ id: number; title: string; event_id: number; plan: EventRemediationPlanType }>
  author: string
  author_name: string
  updated_by: string | null
  updated_by_name: string
  created_at: string
  updated_at: string
  version: number
  can_edit: boolean
  can_delete: boolean
  can_pin: boolean
  attachments?: ProjectNoteAttachment[]
  match_excerpt?: string
  match_fields?: string[]
  matched_terms?: string[]
}

export type MeetingKind = 'week' | 'month'
export type MeetingStatus = 'draft' | 'locked' | 'live' | 'ended'
export type MeetingViewMode = 'preview' | 'reporter' | 'overview'

export interface MeetingReport {
  progress: string
  risk: string
  plans?: string
  conclusion: string
  submitted: boolean
  version?: number
  conclusion_tasks?: MeetingConclusionTask[]
  conclusion_links?: MeetingConclusionTask[]
}

export interface MeetingEvent extends ProjectEvent {
  reasons: string[]
  owner_name: string
  short_plan: string
  long_plan: string
  total: number
  done: number
  overdue: number
  archived_at?: string | null
  event_status?: EventArchiveStatus
  tasks: { id: number; plan: 'short' | 'long'; title: string; assignee_name: string; done: boolean; due_date: string | null; block_reason: string; system?: string }[]
}

export interface MeetingProject extends Project {
  meeting_events?: MeetingEvent[]
  selected_event_ids?: number[]
  event_selection_invalid?: boolean
  milestones: Milestone[]
  todos: Todo[]
  stats: StatsSummary
  all_milestones?: Milestone[]
  all_todos?: Todo[]
  all_stats?: StatsSummary
  minutes: number
  report: MeetingReport
}

export interface MeetingReviewItem extends Todo {
  current_status: TodoStatus | 'deleted' | string
  item_kind?: WorkItemKind
  requirement?: string
  conclusion?: string
  execution_text?: string
  execution_summary?: string
  days_left?: number | null
  overdue_days?: number | null
  event_id?: number | null
  due_date?: string | null
  system?: string
}

export interface MeetingReview {
  meeting_id: number | null
  items: MeetingReviewItem[]
  conclusion_tasks?: MeetingConclusionTask[]
  conclusion_items?: MeetingReviewItem[]
}

export interface Meeting {
  id: number
  title: string
  kind: MeetingKind
  start_date: string
  end_date: string
  scheduled_at: string | null
  place: string
  attendees: string[]
  host: string
  status: MeetingStatus
  current_project_id: number | null
  version: number
  voided_at?: string | null
  projects?: MeetingProject[]
  stats?: StatsSummary
  review?: MeetingReview
  excluded_ids?: number[]
}

export type MeetingListRange = 'all' | 'recent3m' | 'thisMonth'

export interface MeetingKindCounts {
  all: number
  week: number
  month: number
}

export interface MeetingPageQuery {
  page: number
  page_size?: number
  voided?: 0 | 1
  kind?: '' | MeetingKind
  status?: '' | MeetingStatus
  range?: MeetingListRange
  q?: string
  signal?: AbortSignal
}

export interface MeetingPageResponse {
  items: Meeting[]
  total: number
  page: number
  page_size: number
  kind_counts: MeetingKindCounts
}

export interface MeetingPreviewResponse {
  projects: MeetingProject[]
  stats: StatsSummary
}

export interface MeetingAgenda {
  items: Array<{ project_id: number; minutes: number; event_ids?: number[] }>
  excluded_ids: number[]
}

export interface MeetingCreatePayload {
  kind: MeetingKind
  start_date: string
  end_date: string
  scheduled_at: string | null
  place?: string
  attendees: string[]
  title?: string
  summary_ids?: number[]
  initial_agenda?: MeetingAgenda
  start_immediately?: boolean
}

export type ProjectTimelineEntry = Pick<Meeting, 'id' | 'kind' | 'title' | 'host' | 'start_date' | 'end_date' | 'scheduled_at'> & {
  project: Pick<Project, 'reporter' | 'reporter_name' | 'stats'> & { report?: MeetingReport }
}

export type MinutesEdition = 'execution' | 'km'

export interface MinutesSection {
  heading: string
  lines: string[]
}

export interface MinutesRevisionMeta {
  revision: number
  editor: string | null
  at: string | null
}

export interface MinutesResponse {
  edition: MinutesEdition
  title: string
  sections: MinutesSection[]
  revision: number
  latest_revision: number
  revisions: MinutesRevisionMeta[]
  can_revise: boolean
}

export interface AuditEntry {
  id: number
  at: string
  actor: string
  action: string
  object_type: string
  object_id: string
  result?: 'success' | 'failed' | 'pending' | string
  before?: Record<string, unknown> | string | null
  after?: Record<string, unknown> | string | null
}

export interface JiraVerificationRequest {
  token: string
  version: number
  request_id: string
  system_id: string
  original_title: string
  original_assignee: string
  reported_key: string
}

export interface JiraVerifiedIssue {
  token: string
  jira_key: string
  title: string
  request_matched: boolean
  jira_status: string
  jira_assignee_name: string
}

export type JiraVerificationDecision =
  | { action: 'resubmit'; token: string; confirmed: true }
  | { action: 'link'; token: string; jira_key: string; confirmed: true }

export interface JiraVerificationResult {
  state: 'queued' | 'synced'
  jira_key: string | null
}

export interface JiraCreateOptions {
  project_key: string
  category: string
  assignee: string
  estimate_hours: string
  start_date?: string
  end_date?: string
  description?: string
}

export interface JiraSubmitResultItem {
  todo_id: number
  state: 'queued' | 'linked' | 'pending' | 'failed' | string
  error?: string
  jira_key?: string | null
}

// ==================== 季度总结 ====================
export type QuarterlyScope = 'personal' | 'project'
export type QuarterlyStatus = 'draft' | 'final'
export type QuarterlyStyle = 'compact' | 'detail'
export type QuarterlySectionKey = 'overview' | 'results' | 'risks' | 'plans'

export interface QuarterlyProjectOption {
  id: number
  name: string
  can_write: boolean
  group_kind?: GroupKind
  status?: ProjectStatus
}

export interface QuarterlyMetric {
  key: string
  label: string
  value: number
}

export interface QuarterlyTopic {
  key?: string
  name: string
  body: string
  count?: number
}

export interface QuarterlySection {
  key: QuarterlySectionKey | string
  label: string
  text: string
  edited: boolean
  topics?: QuarterlyTopic[]
}

export interface QuarterlyHistoryEntry {
  edition: number
  at: string
  editor?: string | null
  editor_name?: string
}

export interface QuarterlyProjectRow {
  id: number
  name: string
  carry: number
  created: number
  involved: number
  completed: number
  open: number
  late: number
  blocked: number
  future: number
  fixes: number
  reopened?: number
  unverified?: number
}

export interface QuarterlySummaryResponse {
  scope: QuarterlyScope
  year: number
  quarter: number
  project_id: number | null
  group_kind?: GroupKind
  title: string
  start_date: string
  end_date: string
  as_of: string
  ended: boolean
  can_write: boolean
  status: QuarterlyStatus
  version: number
  edition: number
  style: QuarterlyStyle
  metrics: QuarterlyMetric[]
  project_rows?: QuarterlyProjectRow[]
  sections: QuarterlySection[]
  warnings: string[]
  rules?: string[]
  history: QuarterlyHistoryEntry[]
}

export interface QuarterlyEvidenceProjectRef {
  id: number
  name: string
}

export interface QuarterlyEvidenceItem {
  id: string | number
  title: string
  kind: 'task' | 'fix' | 'open' | 'note' | string
  source: string
  day: string
  due_date: string | null
  late: boolean
  assignee: string
  assignee_name?: string
  projects: QuarterlyEvidenceProjectRef[]
  status: string
  incident?: string | null
  detail?: string
  time_unverified?: boolean
  jira_key?: string | null
}

export interface QuarterlyEvidenceResponse {
  items: QuarterlyEvidenceItem[]
  total: number
  page: number
  page_size: number
}

export type QuarterlyWritePayload =
  | {
      action: 'save'
      version: number
      changes: Record<string, string>
    }
  | {
      action: 'generate'
      version: number
      style: QuarterlyStyle
      reset_keys?: string[]
    }
  | {
      action: 'finalize'
      version: number
    }
  | {
      action: 'revise'
      version: number
    }

// ==================== 统一待办、健康度分析、会议结论、知识库与运行监控 ====================
export type ProjectHealthLevel = 'normal' | 'attention' | 'risk' | 'severe'
export type WorkItemKind = 'todo' | 'short_remediation' | 'long_remediation'
export type WorkItemFilter = 'pending' | 'today' | 'due_soon' | 'overdue' | 'blocked' | 'jira_error'

export interface WorkItem extends Todo {
  item_kind: WorkItemKind
  project_name?: string
  project_names?: string[]
  project_ids?: number[]
  milestone_title?: string
  event_id?: number | null
  event_title?: string
  system?: string
  plan?: EventRemediationPlanType
  can_toggle?: boolean
  can_edit?: boolean
  can_create_jira?: boolean
  due_date?: string | null
}

export type DateFilterBy = 'period' | 'created' | 'due' | 'completed' | 'unscheduled'
export type DateFilterPreset =
  | 'all'
  | 'today'
  | 'this_week'
  | 'last_week'
  | 'this_month'
  | 'last_month'
  | 'this_quarter'
  | 'last_quarter'
  | 'this_year'
  | '7d'
  | '30d'
  | 'custom'

export interface WorkItemListQuery {
  scope?: 'mine' | 'team' | 'all'
  others_only?: 1 | boolean
  project_id?: number
  archived?: 1 | boolean
  kind?: 'all' | WorkItemKind
  status?: TodoStatus | string
  priority?: TodoPriority | string
  filter?: WorkItemFilter | string
  assignee?: string
  q?: string
  date_by?: DateFilterBy
  date_from?: string
  date_to?: string
}

export interface MeetingConclusionTask {
  id: number
  todo_id?: number
  item_kind: WorkItemKind
  project_id: number
  project_name?: string
  conclusion?: string
  title: string
  assignee: string
  assignee_name?: string
  end_date: string | null
  due_date?: string | null
  status: 'open' | 'doing' | 'done' | 'deleted' | string
  done?: boolean
  overdue: boolean
  remaining_days: number | null
  block_reason?: string
  jira_key: string | null
  event_id: number | null
  execution_summary?: string
  days_left?: number | null
  overdue_days?: number | null
}

export type MeetingConclusionLinkPayload =
  | {
      project_id: number
      version: number
      action: 'link' | 'unlink'
      item_kind: WorkItemKind
      todo_id: number
    }
  | {
      project_id: number
      version: number
      action: 'create'
      item_kind: 'todo'
      todo: {
        milestone_id: number
        title: string
        assignee: string
        description?: string
        start_date?: string | null
        end_date?: string | null
        priority?: TodoPriority
        status?: TodoStatus
        block_reason?: string
      }
    }
  | {
      project_id: number
      version: number
      action: 'create'
      item_kind: 'short_remediation' | 'long_remediation'
      event_id: number
      todo: {
        plan: EventRemediationPlanType
        title: string
        assignee: string
        priority: TodoPriority
        due_date: string | null
        block_reason: string
      }
    }

export interface ProjectNoteOptionsResponse {
  events: Array<{ id: number; title: string }>
  remediations: Array<{
    id: number
    title: string
    event_id: number
    plan: EventRemediationPlanType
  }>
  jira_keys: string[]
}

export interface ProjectNoteHistoryEntry {
  version: number
  at: string | null
  editor: string
  editor_name?: string
  title: string
  content: string
  category: ProjectNoteCategory
  pinned: boolean
  tags: string[]
  event_ids: number[]
  remediation_ids: number[]
  jira_keys: string[]
  attachments: string[]
  attachments_known?: boolean
}

export interface ProjectHandoverResponse {
  project_id: number
  project_name: string
  reporter: string
  reporter_name?: string
  followers: string[]
  risk: string
  counts: {
    notes: number
    attachments: number
    pinned: number
  }
  items: ProjectNote[]
  text: string
}

export interface KnowledgePageQuery {
  q?: string
  smart?: 1 | 0 | boolean
  project_id?: number
  category?: ProjectNoteCategory | ''
  tag?: string
  favorite?: 1 | boolean
  pinned?: 1 | boolean
  page?: number
  page_size?: number
}

export interface KnowledgePageResponse {
  items: ProjectNote[]
  total: number
  page: number
  page_size: number
}

export interface WorkbenchRow {
  id: string | number
  title: string
  subtitle: string
  route: string
}

export interface WorkbenchStatItem {
  key: string
  label: string
  count: number
  rows: WorkbenchRow[]
}

export interface WorkbenchGroup {
  key: 'mine' | 'today' | 'risks' | string
  label: string
  items: WorkbenchStatItem[]
}

export interface WorkbenchOverviewResponse {
  today: string
  groups: WorkbenchGroup[]
}

export interface AnalyticsProjectItem {
  id: number
  name: string
  health: ProjectHealthLevel
  health_reasons: string[]
  days_since_update: number | null
  total: number
  done: number
  overdue: number
  blocked: number
  due_soon: number
  rate: number | null
}

export interface AnalyticsTrendPoint {
  month: string
  delayed: number
  rate: number | null
}

export interface AnalyticsLoadItem {
  assignee: string
  name: string
  open: number
  overdue: number
  blocked: number
}

export interface AnalyticsOverdueBucket {
  label: string
  count: number
}

export interface AnalyticsStaleProject {
  id: number
  name: string
  days_since_update: number | null
}

export interface AnalyticsRemediationSummary {
  total: number
  done: number
  rate: number | null
  short_total: number
  short_done: number
  long_total: number
  long_done: number
}

export interface AnalyticsRepeatedIncident {
  title: string
  count: number
  projects: Array<{ id: number; name: string; event_ids?: number[] }>
}

export interface AnalyticsOverviewResponse {
  as_of: string
  event_counts: { all: number; active: number }
  health: {
    normal: number
    attention: number
    risk: number
    severe: number
  }
  projects: AnalyticsProjectItem[]
  trend: AnalyticsTrendPoint[]
  load: AnalyticsLoadItem[]
  overdue_distribution: AnalyticsOverdueBucket[]
  stale_projects: AnalyticsStaleProject[]
  remediation: AnalyticsRemediationSummary
  repeated_incidents: AnalyticsRepeatedIncident[]
  warnings: string[]
}

export type SystemStatusItemState = 'ok' | 'warning' | 'error' | 'idle'

export interface SystemStatusMetric {
  label: string
  value: string | number
}

export interface SystemStatusItem {
  key: string
  label: string
  state: SystemStatusItemState
  summary: string
  last_run_at: string | null
  last_success_at: string | null
  last_failure_at: string | null
  last_error: string
  metrics: SystemStatusMetric[]
}

export interface SystemStatusResponse {
  checked_at: string
  items: SystemStatusItem[]
}

// ==================== AI 写作预览、工作总结中心与写作设置 ====================
export type WritingScene =
  | 'summary'
  | 'quarterly'
  | 'workbench'
  | 'todos'
  | 'project'
  | 'progress'
  | 'analytics'
  | 'event'
  | 'remediation'
  | 'agenda'
  | 'minutes'
  | 'conclusion'
  | 'knowledge'
  | 'handover'
  | 'jira'
  | 'screen'
  | 'push'

export type WritingScope = 'personal' | 'project' | 'team'
export type WritingPeriod = 'day' | 'week' | 'month' | 'quarter' | 'year' | 'custom'
export type WritingStyle = 'formal' | 'brief' | 'detail' | 'review'
export type WritingAction = 'generate' | 'shorten' | 'expand' | 'polish' | 'formal' | 'supplement'
export type WritingSectionKey = 'overview' | 'results' | 'risks' | 'plans'

export interface WritingGeneratePayload {
  layout?: 'projects'
  model_id?: string
  scene: WritingScene
  scope?: WritingScope
  project_id?: number | null
  meeting_id?: number | null
  event_id?: number | null
  todo_id?: number | null
  task_id?: number | null
  note_id?: number | null
  note_ids?: number[]
  draft_title?: string
  draft_content?: string
  draft_name?: string
  draft_message?: string
  custom_instruction?: string
  rule_id?: number | null
  edition?: MinutesEdition
  revision?: number | null
  start_date?: string | null
  end_date?: string | null
  period?: WritingPeriod
  style?: WritingStyle
  section?: WritingSectionKey | string
  action?: WritingAction
  text?: string
  filters?: Record<string, string>
}

export interface WritingSection {
  key: WritingSectionKey | string
  label: string
  text: string
  source?: 'llm' | 'records'
}

export interface WritingCitation {
  title: string
  subtitle: string
  route: string
}

export interface WorkItemProjectCount {
  project_id: number
  count: number
}

export interface WritingOutlineItem {
  title: string
  owner: string
  due_date: string
  status: string
  flags: string[]
  detail: string
  route: string
}

export interface WritingOutlineStage {
  title: string
  items: WritingOutlineItem[]
}

export interface WritingOutlineGroup {
  title: string
  urgent: boolean
  stages: WritingOutlineStage[]
}

export interface WritingGenerateResponse {
  layout?: 'projects'
  title: string
  scene: WritingScene | string
  scope: WritingScope | string
  period: WritingPeriod | string
  start_date: string
  end_date: string
  as_of: string
  project_id: number | null
  mode: 'llm' | 'local'
  // Reports created before generation provenance was recorded only have mode.
  generation?: {
    action: WritingAction
    section: string
    submitted: number
    accepted: number
    limited: boolean
    model_id?: string
    model_label?: string
    failure_detail?: string
    fallback_from_unavailable?: boolean
  }
  stale_during_generation?: boolean
  style: WritingStyle | string
  template_name?: string
  template_version?: string
  brief?: string
  analysis?: (WritingSection & { source: 'llm' | 'records' })[]
  outline?: WritingOutlineGroup[]
  sections: WritingSection[]
  project_rows?: QuarterlyProjectRow[]
  metrics: QuarterlyMetric[]
  warnings: string[]
  suggestions: string[]
  citations: WritingCitation[]
  digest: string
  [key: string]: unknown
}

export interface WritingReportListItem {
  id: number
  version: number
  status: 'draft' | 'final'
  title: string
  scope: WritingScope
  project_id: number | null
  start_date: string
  end_date: string
  period: WritingPeriod | string
  updated_at: string
  scene: WritingScene | string
  preview?: string
}

export interface QuarterlyHistoryCard {
  source: 'quarterly'
  scope: QuarterlyScope
  project_id: number | null
  year: number
  quarter: 1 | 2 | 3 | 4
  title: string
  status: 'draft' | 'final'
  edition: number
}

export type SummaryHistoryItem = WritingReportListItem | QuarterlyHistoryCard

export interface WritingReportDetail extends WritingReportListItem {
  document: WritingGenerateResponse
  stale: boolean
}

export type WritingReportAction = 'save' | 'finalize' | 'revise' | 'delete' | 'convert'

export interface WritingSettingsScene {
  key: string
  label: string
  enabled: boolean
}

export type WritingScheduleKey =
  | 'daily'
  | 'weekly'
  | 'monthly'
  | 'quarterly'
  | 'yearly'
  | 'before_meeting'
  | 'after_meeting'
  | 'after_remediation'

export interface WritingSettingsSchedule {
  key: WritingScheduleKey | string
  label: string
  enabled: boolean
  time: string
}

export interface WritingSettingsResponse {
  version: number
  scenes: WritingSettingsScene[]
  schedules: WritingSettingsSchedule[]
}

export interface WritingSettingsSavePayload {
  version: number
  enabled_scenes: string[]
  schedules: Array<{
    key: string
    enabled: boolean
    time: string
  }>
}

export type SprintRiskLevel = 'red' | 'orange' | 'yellow' | 'green' | 'done'
export type SprintDailyBucket = 'overdue' | 'blocked' | 'today' | 'later' | 'yesterday_done' | 'done'

export interface SprintEventPlanRef {
  event_id: number
  plan: EventRemediationPlanType
}

export interface SprintEventTaskRef {
  event_id: number
  task_id: number
}

export interface SprintScope {
  event_ids?: number[]
  event_plans?: SprintEventPlanRef[]
  task_ids?: SprintEventTaskRef[]
  milestone_ids?: number[]
  todo_ids?: number[]
  order?: number
}

export interface SprintScopeTaskOption {
  id: number
  title: string
  plan: EventRemediationPlanType | null
  assignee_name: string
  end_date: string | null
  done: boolean
  overdue: boolean
  blocked: boolean
}

export interface SprintScopePlanOption {
  plan: EventRemediationPlanType
  label: string
  open_count: number
  total_count: number
  overdue_count: number
  tasks: SprintScopeTaskOption[]
}

export interface SprintScopeOption {
  id: number
  kind: 'milestone' | 'event'
  title: string
  jira_key: string | null
  level: string
  meta: string
  open_count: number
  total_count: number
  overdue_count: number
  plans?: SprintScopePlanOption[]
  tasks?: SprintScopeTaskOption[]
}

export interface SprintStats {
  total: number
  open: number
  done: number
  red: number
  orange: number
  yellow: number
  green: number
  overdue: number
  blocked: number
  unscheduled: number
  completion_pct: number
}

export interface SprintTaskItem {
  id: string
  raw_id: number
  dedup_key: string
  item_kind: 'todo' | 'short_remediation' | 'long_remediation'
  project_id: number
  project_name: string
  group_id: string
  group_title: string
  milestone_id: number | null
  event_id: number | null
  plan: EventRemediationPlanType | null
  title: string
  assignee: string
  assignee_name: string
  priority: TodoPriority
  status: TodoStatus
  done: boolean
  start_date: string | null
  end_date: string | null
  visual_start_date: string | null
  visual_end_date: string | null
  has_schedule: boolean
  block_reason: string
  jira_key: string | null
  jira_status: string
  jira_gateway?: boolean
  jira_assignee_account?: string
  completed_at: string | null
  created_at: string | null
  version: number
  can_edit: boolean
  can_toggle: boolean
  risk_level: SprintRiskLevel
  risk_reasons: string[]
  overdue_days: number
  daily_bucket: SprintDailyBucket
  assignee_overloaded: boolean
  assignee_load_count: number
}

export interface SprintGroup {
  id: string
  kind: 'milestone' | 'event'
  raw_id: number
  title: string
  assignee: string | null
  assignee_name: string
  start_date: string | null
  end_date: string | null
  occurred_at: string | null
  level: string
  system: string
  jira_key: string | null
  report_stage: string
  shared_project_count: number
  stats: SprintStats
  items: SprintTaskItem[]
}

export interface SprintProject {
  id: number
  name: string
  group_id: number | null
  group_name: string
  group_kind: GroupKind
  status: ProjectStatus
  archived: boolean
  reporter: string
  reporter_name: string
  followers: string[]
  start_date: string | null
  end_date: string | null
  sprint_active: boolean
  sprint_target_date: string | null
  sprint_scope: SprintScope
  scope_options: SprintScopeOption[]
  scope_selected_count: number
  scope_total_count: number
  scope_filtered: boolean
  scope_stale?: boolean
  target_date: string | null
  days_to_target: number | null
  risk: string
  version: number
  can_manage: boolean
  project_risk: SprintRiskLevel
  stats: SprintStats
  groups: SprintGroup[]
}

export interface SprintCandidate {
  id: number
  name: string
  group_id: number | null
  group_name: string
  group_kind: GroupKind
  status: ProjectStatus
  start_date: string | null
  end_date: string | null
  sprint_active: boolean
  sprint_target_date: string | null
  sprint_scope: SprintScope
  scope_options: SprintScopeOption[]
  reporter: string
  reporter_name: string
  can_manage: boolean
  version: number
}

export interface SprintPersonLoad {
  assignee: string
  assignee_name: string
  active_3d_count: number
  overdue_count: number
  blocked_count: number
  open_total: number
  overloaded: boolean
}

export interface SprintBoardSummary extends SprintStats {
  sprint_project_count: number
  at_risk_projects: number
  overloaded_people: number
  overload_threshold: number
}

export interface SprintBoardResponse {
  today: string
  summary: SprintBoardSummary
  person_loads: SprintPersonLoad[]
  projects: SprintProject[]
  candidates: SprintCandidate[]
}
