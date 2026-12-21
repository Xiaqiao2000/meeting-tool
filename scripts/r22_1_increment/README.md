# r22.1 桌面浏览器兼容补丁

适用于已用 r22 原包升级的麒麟 ARM64 单机普通账号部署。前端生产构建以桌面 Chrome 80 为最低兼容目标，覆盖 Chrome 90 和 112。后端版本保持 r22，数据库沿用原有迁移，无需 SQL。上一个版本的复现步骤见 [r21 到 r22](../r22_increment/README.md)，需要使用提交 `fbb3ebb` 的源代码。

## 构建和验证

在含本次补丁的干净仓库根目录执行。使用 Python 3.11、Node.js 和 npm，准备在仓库外单独保存的原始 r22 增量包。构建器不会连接数据库、执行升级脚本或读取现场配置。若已有补丁包，可直接执行验证和回归测试，无需安装前端依赖。

```sh
BASE="$HOME/Downloads/ops-meetings-r22.tar.gz"
OUT="$PWD/.local/release-r22.1"
ARCHIVE="$OUT/ops-meetings-r22.1.tar.gz"

(cd frontend && npm ci && node --test tests/*.test.mjs)
python3.11 scripts/r22_1_increment/build.py --base "$BASE" --out "$OUT"
python3.11 scripts/r22_1_increment/verify.py --base "$BASE" --archive "$ARCHIVE"
python3.11 scripts/r22_1_increment/test_release.py --base "$BASE" --archive "$ARCHIVE"
```

输出目录中已有同名文件时构建会停止。重新验证不需要删除已有文件。

| 校验对象 | SHA-256 |
| --- | --- |
| r22 原包 | `e9fb945e57258b8b5ae35a3738a069e87e0bbd238db025b5cd4429671d21fe03` |
| r22.1 交付包 | `1f9085b49a9684fb331f99f83b43466e64c7f9b108369f8ca8a43855b6cf0ef4` |

[构建器](build.py) 会核对 r22 原包和文件清单，执行类型检查，再用[发布构建入口](../../frontend/scripts/r22-site.mjs) 在临时目录生成静态文件。头像沿用 r22 已有资源。旧安装目录名从校验通过的原包读取，仅在内存中填入模板。请勿直接执行模板。

[校验器](verify.py) 会核对压缩格式、路径、权限、内容、清单和原始 tar 摘要，并执行敏感信息检查。包内 88 个文件包括 1 个页面入口、44 个 JS、38 个 CSS 及 5 个脚本、说明和校验文件。受管文件从 223 个变为 224 个，回退后恢复为 223 个。压缩库版本可能影响压缩字节，交付前需核对上表的压缩包摘要。

## 使用和回退

按解压后的《现场说明》先执行 `--status`。升级和回退会备份或恢复原前端文件，短暂重启原本运行的 Web，保持其他服务不变。原来停止的 Web 仍保持停止。升级后强制刷新浏览器，并复核项目列表、待办日期、报告草稿、Jira 系统菜单和投屏。

请保留原包和两个版本的安装记录。补丁生效后用 r22.1 包查看前端状态或执行 `--rollback`。旧版 r22 脚本只识别补丁前的文件清单。后续升级须按实际前端版本选择基线。
