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
  jira_assignee_account?: string
  jira_assignee_name?: string
  sync_state: JiraSyncState
  sync_error: string
}

export type JiraTodo = Pick<Todo,
  'id' | 'project_id' | 'title' | 'priority' | 'assignee' | 'start_date' | 'end_date' |
  'jira_key' | 'jira_status' | 'jira_gateway' | 'jira_assignee_account' | 'jira_assignee_name' |
  'sync_state' | 'sync_error'
>

export interface TodoListQuery {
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
  version: number
  milestones?: Milestone[]
  todos?: Todo[]
  stats?: StatsSummary
}

export interface ProjectListItem extends Project {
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
  system_ids?: string[]
  level?: string
  affected_service?: string
  handle_process?: string
  event_reason_type?: string
}

export type EventRemediationPlanType = 'short' | 'long'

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
  block_reason: string
  done: boolean
  can_toggle: boolean
}

export interface EventRemediationDetail {
  event: ProjectEvent
  version: number
  owner: string
  owner_name: string
  short_plan: string
  long_plan: string
  can_manage: boolean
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
  version: number
  updated_at?: string
  created_by?: string
  created_by_name?: string
}

export interface ProjectSummaryOverview {
  created: number
  completed: number
  open: number
  blocked: number
  overdue: number
  events: number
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
  title: string
  category: ProjectNoteCategory
  content: string
  pinned: boolean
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
}

export type MeetingKind = 'week' | 'month'
export type MeetingStatus = 'draft' | 'locked' | 'live' | 'ended'
export type MeetingViewMode = 'preview' | 'reporter' | 'overview'

export interface MeetingReport {
  progress: string
  risk: string
  conclusion: string
  submitted: boolean
  version?: number
}

export interface MeetingEvent extends ProjectEvent {
  reasons: string[]
  owner_name: string
  short_plan: string
  long_plan: string
  total: number
  done: number
  overdue: number
  tasks: { id: number; plan: 'short' | 'long'; title: string; assignee_name: string; done: boolean; due_date: string | null; block_reason: string }[]
}

export interface MeetingProject extends Project {
  meeting_events?: MeetingEvent[]
  milestones: Milestone[]
  todos: Todo[]
  stats: StatsSummary
  minutes: number
  report: MeetingReport
}

export interface MeetingReviewItem extends Todo {
  current_status: TodoStatus | 'deleted' | string
}

export interface MeetingReview {
  meeting_id: number | null
  items: MeetingReviewItem[]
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

export interface MeetingCreatePayload {
  kind: MeetingKind
  start_date: string
  end_date: string
  scheduled_at: string | null
  place?: string
  attendees: string[]
  title?: string
  summary_ids?: number[]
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

export interface JiraCreateOptions {
  project_key: string
  category: string
  assignee: string
  estimate_hours: string
  start_date?: string
  end_date?: string
}

export interface JiraSubmitResultItem {
  todo_id: number
  state: 'queued' | 'linked' | 'pending' | 'failed' | string
  error?: string
  jira_key?: string | null
}
