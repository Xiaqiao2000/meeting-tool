# meeting-tool

用于项目跟进和会议协作的 Web 应用。项目页可以维护里程碑、跟进任务、汇报进度和记录项目经验。会议主持人可以编排议程、投屏和生成纪要。工具助手支持只读问答。

## 本机开发

使用 Python 3.11、MySQL 8.0、Node.js 和 npm。为开发环境准备独立空库。使用 UTF-8 编码并允许开发账号在该库建表。不要连接生产库。

在仓库根目录创建虚拟环境，安装后端依赖，复制配置模板。

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements.txt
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
npm run build
```

构建产物在 frontend/dist。部署时同步整个目录，保留 assets/usage.md 供助手检索。反向代理须与 OPS_BASE_PATH 匹配。留言单文件最多 10 MiB，每帖最多 10 个。代理应允许附件保存接口接收 101 MiB 的表单。附件需存放在受访问控制、可持久保存的目录，配置 OPS_NOTE_ATTACHMENT_DIR，并与数据库一起备份。

## 可选联动

- 内网问答需同时设置 ASSISTANT_LLM_URL 和 ASSISTANT_LLM_API_KEY。可填写 ASSISTANT_LLM_MODEL。模板中保留空值时仅使用站内检索。启用模型后，相关问题、历史和检索摘要会发送给配置的模型服务。不要录入敏感信息。
- OPS_ROBOT_URL 用于消息推送。项目总结提醒要求所有收件人资料齐全。逾期提醒可跳过缺号成员，同一成员每天最多提醒一次。
- LDAP、事件采集、CMDB 和 Jira 须对接自己的服务。未配置的第三方服务不可用。仅在获准的环境中启动后台任务。
- 使用说明见 [操作手册](frontend/src/content/使用手册.md)。

本仓库提供应用源码、迁移、配置模板和使用合成数据的回归用例。现有实例升级前，请核对迁移、附件目录、反向代理与本地配置。本仓库不含现场数据、部署凭据或历史升级包。
