# r24 应用与数据库增量升级包

对应[变更清单](../../docs/2026-12-28-r24.md)和本目录所在的代码版本。适用通过原包 `ops-meetings-r23.tar.gz` 完成升级的 **前后端 r23 + 数据库 0026（41 条迁移）** 麒麟 V10 ARM64 Linux 单机普通部署账号环境，保留桌面 Chrome 80 及以上构建目标。

## 从干净源码构建与离线核对

在仓库根目录执行（使用 Python 3.11+、Node.js 和 npm；原始 `ops-meetings-r23.tar.gz` 单独存放；无需连接数据库或现有运行站点）：

```sh
BASE="/path/to/ops-meetings-r23.tar.gz"
OUT="./发布包/r24-接口与心跳"
DELIVER="./outputs/r24-接口与心跳"
ARCHIVE="$OUT/ops-meetings-r24.tar.gz"

(cd frontend && npm ci && node --test tests/*.test.mjs)
python scripts/r24_increment/package.py --base "$BASE" --out "$OUT" --deliver "$DELIVER"
python scripts/r24_increment/package.py --base "$BASE" --archive "$ARCHIVE"
python scripts/r24_increment/test_release.py --base "$BASE" --archive "$ARCHIVE"
```

构建器拒绝覆盖已存在的同名压缩包，校验前端源码为 `LF` 换行符（Windows 构建前请使用 `git -c core.autocrlf=false` 检出干净副本，避免 CRLF 改变 Vue scoped CSS 哈希），并固定归档成员排序、权限与时间戳（`mtime=0`），以实现跨平台逐字节可复现构建。

## 构建与验收范围

编排面板在数据加载成功后开放，保存时校验打开面板时的项目版本。删除最后一条选定明细，或切换项目类型使原明细失效且未重选时，项目自动退出冲刺并保留目标日。剩余明细、排序及主动选择的整项目范围保持不变。选定的整改阶段在最后一条任务删除或移至另一阶段后移出范围，单独选定的任务跨阶段移动时保留。共享整改任务同步清理所有关联项目，SDK 联动删除在成功后生效。

后台心跳按服务标识单条插入或更新，避免并发首次写入时先锁定空记录所在的区间。保留最近成功和失败时间，写入异常仍记告警。无需为此修改表结构或数据库隔离级别。

CMDB 投产系统清单从 `page=1` 开始，每页 `pageSize=500`。仅接受字符串 `code="0000"` 和 `data` 数组。分页响应满 500 条时继续查询，按系统 ID 去重，完整读取成功后缓存 5 分钟。

Jira 网关查单仅接受字符串 `code="0000"` 和 `data` 对象，校验工单号与状态。建单仍要求整数 `retCode=200` 与 `retData.key`。普通待办与整改工单在下次成功回查后自动清除失败提示，无需重新建单。

- [构建器](package.py)：固定 `ops-meetings-r23.tar.gz` 原包大小与 SHA-256，校验 `r22 → r22.1 → r23` 安装记录链，复用前端类型检查与[发布构建入口](../../frontend/scripts/r22-site.mjs)，沿用已有头像资源，仅打入 17 个后端增量文件（14 个更新 + 3 个新增）与前端差异资源。
- [数据库计划](schema_plan.py)与[库迁移脚本](templates/database.py.in)：仅在 `omt_project` 新增 3 个向后兼容字段（`sprint_active`、`sprint_target_date`、`sprint_scope`，零新表、零物理外键），登记迁移 `0027_project_sprint`、`0028_project_sprint_scope`（41 → 43 条）；自动生成可重复执行的 `r24_升级.sql` 与带数据保护拦截的 `r24_回滚.sql`。
- [离线与状态机测试](test_release.py)：覆盖原包篡改、归档完整性、路径越界、敏感信息扫描、SQL 保护规则，以及提取后真实 `upgrade.py` + `database.py` 在隔离沙箱中的检查、取消、升级、重复升级、回退、重复回退、重新升级、DML-only 账号、写入失败自动回退与中断恢复。

## 运维操作

参阅[现场说明](templates/现场说明.md.in)与[DBA 执行步骤](templates/DBA执行步骤.md.in)。现场始终使用原部署账号先执行 `bash 一键升级.sh --status` 核对基线。应用回退默认保留 3 个兼容字段及已写入的冲刺配置数据，仅恢复 `r23` 应用文件与 `0026` 迁移记录；请勿删除历史安装记录目录。
