# 普通待办的 Jira 人工核实

仅允许参与该项目的系统 SRE 或专用管理员处理在用普通项目中未关联工单、待办与唯一未完成建单任务都为 `uncertain` 的网关请求。会中主持人临时代建权限不包含此操作。普通重试、批量重试、事件整改和旧版直连接口不走此流程。

- `GET /api/projects` 对符合权限且有待核实项的项目返回 `jira_pending_count` 和 `jira_pending_todo_id`。管理页可用 `GET /api/todos?include_verification=1` 读取本人有权核实的行的 `jira_request_id`。这些字段只作入口提示，操作时重新检查权限和任务状态。
- `GET /api/jira/verification/{todo_id}` 仅查本站，返回 `version`、`request_id`、`system_id`、`original_title`、`original_assignee`、`reported_key` 和签名 `token`。这里的 `request_id` 是原建单请求编号，与本次网页操作的排查编号不同。
- 在同一路径 `POST`，会话和 CSRF 要求与普通待办一致。令牌有效期 10 分钟，绑定操作者、项目、待办版本、原任务及尝试。不得在请求中增改建单字段。

| 操作 | JSON 请求字段 | 成功结果 |
| --- | --- | --- |
| 查已有工单 | `action="lookup"`、原令牌 `token`、`jira_key` | 200，返回工单号、`title`、`jira_status`、`jira_assignee_name`、`request_matched` 和关联专用 `token` |
| 关联 | `action="link"`、最近一次核对成功的关联令牌 `token`、同一 `jira_key`、`confirmed=true` | 200，`state="synced"` 和 `jira_key`，不会发送建单请求 |
| 确认未建单并重提 | `action="resubmit"`、原令牌 `token`、`confirmed=true` | 202，`state="queued"` 和 `jira_key=null`，沿用原建单任务与请求编号 |

核单使用现有查单接口。返回的工单号、状态必须有效。若网关提供标题、建单请求编号或系统 ID，必须与原请求相符。缺少原编号时 `request_matched=false`，需人工对照原始网关记录核实工单归属。发现确切的原建单回执后，即使状态缺失或标题已变也会锁定单号并拒绝重提。核单期间暂时阻止其他决定。再次核单会使上一次的关联凭据失效。

`confirmed=true` 表示已人工核实对应结果。重提前还须确认原请求已停止处理。权限不足返回 403，令牌过期、记录变化、单号冲突或已有明确建单证据时的重提返回 409。查单服务不可用返回 502。请求中断时应先刷新状态，不自动重复写入。成功决定写入 `jira_verify` 审计，`GET /api/audit?action=jira_verify&limit=10` 可查最近记录。
