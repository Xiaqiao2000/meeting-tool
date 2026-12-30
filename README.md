# meeting-tool

项目主线（ops-meetings）用于项目跟进和会议协作。按里程碑查看待办与 Jira 状态，在会议中跟进议程、纪要和结论，整理工作总结、季度总结与经验知识库。工具助手可查询授权范围内的记录，写作功能可生成供人工核对的草稿。

[操作手册](frontend/src/content/使用手册.md) · [Jira 网关配置示例](backend/config/jira-gateway.example.json) · [r24 变更清单](docs/2026-12-28-r24.md) · [r23 修复清单](docs/2026-12-23-r23.md) · [r22 修复清单](docs/2026-12-21-r22.md) · [2026-12-20 更新清单](docs/2026-12-20-update.md)

## 本机开发

使用 Python 3.11、MySQL 8.0、Node.js 和 npm。为开发环境准备独立空库。使用 UTF-8 编码并允许开发账号在该库建表。不要连接生产库。

在仓库根目录创建虚拟环境，安装后端依赖，复制配置模板。

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements-public.txt
cp .env.example .env
```

在本机的 .env 中设置 OPS_SECRET_KEY、OPS_DB_HOST、OPS_DB_PORT、OPS_DB_NAME、OPS_DB_USER 和 OPS_DB_PASSWORD。使用独立随机密钥。仅在隔离开发环境使用本机密码登录。若通过 shell 加载文件，请用安全的 shell 引号包住包含特殊字符的值。程序从进程环境中取值。

```sh
set -a
. ./.env
set +a
python backend/manage.py migrate
python backend/manage.py setup_local_admin
python backend/manage.py runserver localhost:8786
```

在另一个终端启动前端，打开 Vite 显示的本机地址。首次登录使用刚设置的本机管理员账号。

```sh
cd frontend
npm ci
npm run dev
```

## 检查和构建

后端测试使用单独的测试库，开发账号须有创建和删除该测试库的权限。在已加载上述开发环境变量的终端执行。

```sh
cd backend
python manage.py test ops --testrunner ops.test_runner.IsolatedLogRunner
cd ../frontend
node --test tests/*.test.mjs
npm run build
```

前端生产构建以桌面 Chrome 80 为最低兼容目标，覆盖 Chrome 90 和 112。旧版浏览器会使用列表复制、焦点、弹窗定位和布局的兼容处理。大屏缺少容器查询时按窗口宽度计算断点，临界宽度的换行可能略有不同。兼容性验收使用生产构建，Vite 热更新客户端不在范围内。

## 会议事件与冲刺看板

会议汇报默认显示前 4 起事件，可直接滚动或拖动右侧滑条，展开后最多同时显示 8 起，收起时保留当前选中项。项目详情的「冲刺看板」可切换「风险甘特图」和「每日任务清单」。

## 普通待办的 Jira 人工核实

参与该在用普通项目的系统 SRE 或专用管理员，可从「项目管理」的「Jira 待核实」、项目待办行、「待办列表」的「Jira 异常」或「后台设置 → Jira 同步状态」进入人工核实。仅处理未关联工单且处于 `uncertain` 的网关建单请求。

先用原建单请求编号核对网关和 Jira。已建单时输入原工单号并核对，确认归属后关联已有工单。若编号缺失、结果仍不明，请暂停处理。只有确认未建单且原请求已停止处理，才能选择重新提交。重提会把原任务重新排队，继续使用原建单字段和 `X-Request-ID`。网关地址、系统字段名和账号映射仍按执行时的配置读取。配置发生过变化时，应先核实目标系统和账号。相同请求编号不代表上游保证去重。

后台的最近核实记录和 `jira_verify` 审计日志记录人工决定。是否建单成功以随后回填的工单号为准。若再次失去回执，需重新核实。详见 [接口说明](docs/jira-verification.md)。

## 增量升级包

- [r25 → r26 应用增量升级](scripts/r26_increment/README.md) 更新会中事件列表与滚动、冲刺看板和普通待办的 Jira 人工核实，沿用数据库 0028。
- [首版 r24 → r25 应用增量升级](scripts/r25_increment/README.md) 支持两种 Jira 回执，补齐 CMDB 查询、后台心跳及冲刺修复。保持数据库 0028。
- [r23 → r24 应用与数据库增量升级](scripts/r24_increment/README.md) 新增项目冲刺与 4 色风险甘特图（含事件维护项目子事件/阶段里程碑拖拽编排）及全局审计缺陷修复，在 `omt_project` 新增 3 个兼容字段（迁移 `0026 → 0028`），含一键升级、DBA SQL、离线校验与回退。
- [r22 后端与 r22.1 前端 → r23](scripts/r23_increment/README.md) 更新事件报告权限、质检、建单、会议与分析，含升级、校验和回退，沿用 r22 数据库结构。
- [r22 → r22.1 前端兼容补丁](scripts/r22_1_increment/README.md) 只替换前端资源，保留后端 r22 和数据库，带版本核对、备份及回退脚本。
- [r21 → r22 构建与验证](scripts/r22_increment/README.md) 使用提交 `fbb3ebb` 的源码和单独保存的 r21 原包，生成带一键升级、回退脚本及两份数据库 SQL 的 r22 增量包。常规源码开发无需准备历史安装包。

## 部署提示

- r26 源码使用 `ops.0028_project_sprint_scope`，从 r23 升级前备份并按上方 r24 说明核对迁移。旧版请先备份数据库，再按[升级提示](docs/2026-12-20-update.md#升级提示)核对迁移并同步更新前后端。
- 业务站需显式配置 `OPS_PUBLIC_ORIGIN` 和 `OPS_FRONTEND_DIST`。构建产物位于 `frontend/dist`，部署时保留整个目录，包括助手检索用的 `assets/usage.md`。反向代理路径须与 `OPS_BASE_PATH` 匹配。新站点示例使用 `/ops-meetings`，已有站点沿用自己的路径。
- 留言附件每个最多 10 MiB，每帖最多 10 个。代理应允许保存接口接收 101 MiB 的表单，并能写入请求体临时目录。使用 `OPS_NOTE_ATTACHMENT_DIR` 指定受访问控制的持久目录。
- 数据表关联由应用维护。升级前备份数据库、附件、站点密钥、模型和规则配置。请勿提交本地 `.env`、`.local/` 或实际网关配置。

## 可选联动

- 在「后台设置 → AI 与模型管理」配置模型，也可通过 `ASSISTANT_LLM_URL`、`ASSISTANT_LLM_API_KEY` 和可选的 `ASSISTANT_LLM_MODEL` 提供部署配置。未接入模型时可用站内速查。启用模型后，问题、相关历史和检索摘要可能发送给已配置的服务，请按数据授权选择接入地址。
- Jira 网关配置使用 `OPS_JIRA_CREATE_CONFIG` 指向仓库外的 JSON 文件。建单使用 `url`，状态查询使用 `query_url`。建单出站默认使用 `systemId`，旧网关可在现有 Jira JSON 配置中设置 `"create_system_field": "project_key"`。表单和已排队任务继续使用 `project_key`。每次只发送一个系统字段，结果不明时按请求编号核对，禁止换字段重发。建单与查单分别识别旧版整数 `retCode=200` 和 `retData` 对象，或新版字符串 `code="0000"` 和 `data` 对象。混合结构和非成功码不采信。建单读取 `key`，查询传入 `issue_key` 和 `format="yes"`。核对「工单号」与非空「状态」，「经办人」仅用于显示。成功回查后自动清除查单失败提示。启动 `jira_worker` 后，后台每分钟检查 Jira 状态，单独展示接口返回值，保留本地待办的完成状态。
- OPS_ROBOT_URL 用于消息推送。项目总结提醒要求所有收件人资料齐全。逾期提醒可跳过缺号成员，同一成员每天最多提醒一次。
- 用 `OPS_CMDB_SYSTEM_URL` 指定完整接口地址。CMDB 投产系统清单从 `page=1` 开始，每页 `pageSize=500`。仅接受字符串 `code="0000"` 和 `data` 数组。分页响应满 500 条时继续查询，按系统 ID 去重，完整读取成功后缓存 5 分钟。
- LDAP、事件采集和 CMDB 须对接自己的服务。未配置的第三方服务不可用。仅在获准的环境中启动后台任务。

本仓库提供应用源码、迁移、配置模板和使用合成数据的回归用例。现有实例升级前，请核对迁移、附件目录、反向代理与本地配置。本仓库不含现场数据、部署凭据或历史升级包。
