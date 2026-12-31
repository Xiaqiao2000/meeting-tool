import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { classifyJiraFourState } from '../src/utils/jiraDisplay.ts'

test('Jira 任务状态按未开始/进行中/已完成/已取消四种状态区分着色', () => {
  const cases = [
    ['未开始', 'not_started', '未开始', 'jira-st-not-started'],
    ['待处理', 'not_started', '未开始', 'jira-st-not-started'],
    ['To Do', 'not_started', '未开始', 'jira-st-not-started'],
    ['进行中', 'in_progress', '进行中', 'jira-st-in-progress'],
    ['处理中', 'in_progress', '进行中', 'jira-st-in-progress'],
    ['In Progress', 'in_progress', '进行中', 'jira-st-in-progress'],
    ['已完成', 'done', '已完成', 'jira-st-done'],
    ['Closed', 'done', '已完成', 'jira-st-done'],
    ['已取消', 'cancelled', '已取消', 'jira-st-cancelled'],
    ['已作废', 'cancelled', '已取消', 'jira-st-cancelled'],
    ['Cancelled', 'cancelled', '已取消', 'jira-st-cancelled'],
    ['已驳回', 'cancelled', '已取消', 'jira-st-cancelled']
  ]
  for (const [raw, key, label, pillClass] of cases) {
    const res = classifyJiraFourState(raw)
    assert.equal(res.key, key, raw)
    assert.equal(res.label, label, raw)
    assert.equal(res.pillClass, pillClass, raw)
  }
  // 无远端状态时按本地状态回落
  assert.equal(classifyJiraFourState('', { localDone: true }).key, 'done')
  assert.equal(classifyJiraFourState('', { localStatus: 'doing' }).key, 'in_progress')
  assert.equal(classifyJiraFourState('').key, 'not_started')
})

test('事件报告正式预览模式隐藏批量转待办与查看跟进待办按钮', () => {
  const src = readFileSync(new URL('../src/views/projects/IncidentReportWorkspace.vue', import.meta.url), 'utf8')
  assert.match(src, /<div v-if="showEditor" class="ir-sec-ops">/)
  assert.match(src, /<JiraKeyBadge/)
  assert.match(src, /ir-review-pill-trigger/)
  assert.match(src, /ir-hint-bubble/)
})

test('会议页面已移除 OPS 投屏与作废会议按钮，并支持左右折叠边框与左侧子事件下拉', () => {
  const detailSrc = readFileSync(new URL('../src/views/meetings/MeetingDetailView.vue', import.meta.url), 'utf8')
  assert.doesNotMatch(detailSrc, />OPS 投屏</)
  assert.doesNotMatch(detailSrc, />作废会议</)
  assert.match(detailSrc, /md-hover-bubble/)

  const layoutSrc = readFileSync(new URL('../src/components/AppLayout.vue', import.meta.url), 'utf8')
  assert.match(layoutSrc, /sidebarCollapsed/)
  assert.match(layoutSrc, /userMenuItems/)

  const reporterSrc = readFileSync(new URL('../src/views/meetings/MeetingReporterTab.vue', import.meta.url), 'utf8')
  assert.match(reporterSrc, /agendaSidebarCollapsed/)
  assert.match(reporterSrc, /sidebar-event-dropdown/)
  assert.doesNotMatch(reporterSrc, /<MeetingEventSwitch/)
  assert.doesNotMatch(reporterSrc, />投屏此项目</)
})

test('去除锁定议程环节：会议创建支持直接开会，筹备中可直接点击开始会议', () => {
  const detailSrc = readFileSync(new URL('../src/views/meetings/MeetingDetailView.vue', import.meta.url), 'utf8')
  assert.doesNotMatch(detailSrc, /锁定议程/)
  assert.doesNotMatch(detailSrc, /lockModalOpen/)
  assert.match(detailSrc, /meeting\.status === 'draft' \|\| meeting\.status === 'locked'/)
  assert.match(detailSrc, /stealth/)

  const createSrc = readFileSync(new URL('../src/views/meetings/MeetingCreateView.vue', import.meta.url), 'utf8')
  assert.match(createSrc, /start_immediately/)
  assert.match(createSrc, /创建并开始会议/)
  assert.match(createSrc, /保存为筹备草稿/)

  const listSrc = readFileSync(new URL('../src/views/meetings/MeetingListView.vue', import.meta.url), 'utf8')
  assert.doesNotMatch(listSrc, /<option value="locked">/)
})

test('事件支持进行中/已归档状态与归档按钮，并突出常驻编辑报告与正式预览切换', () => {
  const remSrc = readFileSync(new URL('../src/views/projects/ProjectEventRemediationPanel.vue', import.meta.url), 'utf8')
  assert.match(remSrc, /archiveScope/)
  assert.match(remSrc, /事件归档/)
  assert.match(remSrc, /恢复进行中/)
  assert.match(remSrc, /已归档/)
  assert.match(remSrc, /rem-report-mode-switch/)
  assert.match(remSrc, /编辑报告/)
  assert.match(remSrc, /正式预览/)

  const wsSrc = readFileSync(new URL('../src/views/projects/IncidentReportWorkspace.vue', import.meta.url), 'utf8')
  assert.match(wsSrc, /const showEditor = computed\(\(\) => currentViewMode\.value === 'edit' && canEdit\.value\)/)
  assert.match(wsSrc, /ir-compact-edit-bar/)

  const reporterSrc = readFileSync(new URL('../src/views/meetings/MeetingReporterTab.vue', import.meta.url), 'utf8')
  assert.match(reporterSrc, /mew-report-mode-switch/)
  assert.match(reporterSrc, /:hide-detail-action-menu="true"/)
  assert.match(reporterSrc, /toggle_archive/)
  assert.doesNotMatch(reporterSrc, /项目待办分析 ▾/)

  const ddSrc = readFileSync(new URL('../src/components/ActionDropdown.vue', import.meta.url), 'utf8')
  assert.match(ddSrc, /ad-stealth/)
})

test('会议中心项目汇报里程碑与待办与项目管理详情页视图对齐', () => {
  const reporterSrc = readFileSync(new URL('../src/views/meetings/MeetingReporterTab.vue', import.meta.url), 'utf8')
  assert.match(reporterSrc, /liveProjectDetail/)
  assert.match(reporterSrc, /proj\.all_todos/)
  assert.match(reporterSrc, /displayProjectStats/)
  assert.match(reporterSrc, /ms-toolbar-surface/)
  assert.match(reporterSrc, /class="ms-card"/)
  assert.match(reporterSrc, /class="table ms-todo-table"/)
  assert.match(reporterSrc, /class="todo-detail-row"/)
  assert.match(reporterSrc, /class="todo-detail-panel"/)
  assert.match(reporterSrc, /在此里程碑下新增待办/)

  const projectSrc = readFileSync(new URL('../src/views/projects/ProjectDetailView.vue', import.meta.url), 'utf8')
  assert.match(projectSrc, /class="todo-detail-row"/)
  assert.match(projectSrc, /class="todo-detail-panel"/)

  const leaderSrc = readFileSync(new URL('../src/views/meetings/MeetingLeaderTab.vue', import.meta.url), 'utf8')
  assert.match(leaderSrc, /projectDisplayTodos/)
  assert.match(leaderSrc, /p\.all_todos/)
  assert.match(leaderSrc, /所属里程碑/)
})
