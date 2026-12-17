import test from 'node:test'
import assert from 'node:assert/strict'
import {
  jiraAssigneeText, jiraFields, jiraReadFailed, jiraStatusClass, jiraStatusText, mergeJiraFields, syncStateMeta
} from '../src/utils/format.ts'
import { canRetryJiraTodo, canInlineCreateJiraTodo } from '../src/utils/jiraActions.ts'

const linked = {
  id: 7, jira_key: 'DEMO-7', jira_status: '待复核 / Ready for QA', sync_state: 'synced',
  sync_error: '', jira_gateway: true, status: 'open'
}

test('Jira 已知状态按完整名称着色，定制状态不误判，原文不变', () => {
  for (const [status, expected] of [
    ['待办', 'tag-warning'], [' 处理中 ', 'tag-processing'], ['In Progress', 'tag-processing'],
    ['已完成', 'tag-success'], ['Closed', 'tag-success'], ['阻塞', 'tag-error'],
    ['未完成', 'tag-default'], ['已关闭待重开', 'tag-default'], ['交接 / QA', 'tag-default']
  ]) {
    assert.equal(jiraStatusClass(status), expected)
    assert.equal(jiraStatusText({ ...linked, jira_status: status }), status)
  }
  assert.equal(jiraStatusClass(null), 'tag-default')
})

test('工单号、远端原文与本地状态互不覆盖，非网关也保留原文', () => {
  for (const jira_gateway of [true, false]) {
    for (const sync_state of ['synced', 'queued', 'running', 'pending', 'failed', 'uncertain']) {
      const item = { ...linked, sync_state, jira_gateway }
      assert.equal(jiraStatusText(item), linked.jira_status)
      assert.equal(jiraFields(item).jira_key, linked.jira_key)
      assert.equal(item.status, 'open')
      assert.notEqual(syncStateMeta(item).cls, 'tag-success')
      assert.ok(!syncStateMeta(item).label.includes(linked.jira_status))
    }
  }
  assert.equal(jiraStatusText({ ...linked, jira_status: '' }), '待回查')
  assert.equal(jiraStatusText({ ...linked, jira_status: '  ' }), '待回查')
  assert.equal(jiraStatusText({ ...linked, jira_status: ' 完成  /  关闭 ' }), ' 完成  /  关闭 ')
})

test('查单失败保留上次原文，不开放重试建单；建单失败仍按权限重试', () => {
  const stale = { ...linked, sync_error: '查单暂时失败' }
  assert.equal(jiraReadFailed(stale), true)
  assert.equal(jiraStatusText(stale), linked.jira_status)
  assert.equal(syncStateMeta(stale).label, '查单失败')
  assert.equal(canRetryJiraTodo(stale, true), false)
  assert.equal(canInlineCreateJiraTodo(stale, true), false)
  const failed = { ...stale, sync_state: 'failed', jira_key: null, jira_status: '' }
  assert.equal(jiraReadFailed(failed), false)
  assert.equal(canRetryJiraTodo(failed, true), true)
  assert.equal(canRetryJiraTodo(failed, false), false)
  assert.equal(jiraStatusText(failed), '—')
})

test('缺少 Jira 经办人时不推断未分配或借用本地跟进人', () => {
  assert.equal(jiraAssigneeText({ ...linked, assignee: 'local' }), '')
  assert.equal(jiraAssigneeText({ jira_assignee_account: 'demo' }), 'demo')
  assert.equal(jiraAssigneeText({ jira_assignee_name: '小林', jira_assignee_account: 'demo' }), '小林（demo）')
})

test('日期筛选只替换 Jira 字段，会议整改透传字段并允许旧快照缺省', () => {
  const fresh = { ...linked, jira_status: '已验收', status: 'done', sync_error: '' }
  const prior = { ...linked, sync_error: '早前异常', version: 1 }
  const unrelated = { ...linked, id: 9 }
  const [row, other] = mergeJiraFields([prior, unrelated], [{ ...fresh, version: 2 }])
  assert.equal(row.status, 'open')
  assert.equal(row.version, 1)
  assert.equal(other, unrelated)
  assert.equal(prior.sync_error, '早前异常')
  assert.equal(row.jira_status, '已验收')
  assert.equal(row.sync_error, '')
  assert.equal(jiraFields(fresh).jira_key, 'DEMO-7')
  assert.equal(jiraFields({ id: 7 }).jira_key, null)
  assert.equal(jiraFields({ id: 7 }).sync_state, 'unlinked')
})
