# r23 应用增量升级包

对应[修复清单](../../docs/2026-12-23-r23.md)和应用提交 `ebc9906`。适用于已完成 r22 升级并安装 r22.1 前端兼容补丁的麒麟 ARM64 单机普通账号环境。用户无需再次执行兼容升级。保留桌面 Chrome 80 的构建目标和原数据库的 0026 迁移。

## 从本次交付的 Git 版本复现

在含本构建工具和对应应用版本的干净仓库根目录操作。使用 Python 3.11、Node.js 和 npm。原始 r22.1 包单独存放。仅校验、运行归档测试时不需要前端依赖。构建无需数据库、部署目录和原站点配置。

```sh
BASE="$HOME/Downloads/ops-meetings-r22.1.tar.gz"
OUT="$HOME/Downloads/build-r23"
ARCHIVE="$OUT/ops-meetings-r23.tar.gz"
(cd frontend && npm ci && node --test tests/*.test.mjs)
python3.11 scripts/r23_increment/package.py --base "$BASE" --out "$OUT"
python3.11 scripts/r23_increment/package.py --base "$BASE" --archive "$ARCHIVE"
python3.11 scripts/r23_increment/test_release.py --base "$BASE" --archive "$ARCHIVE"
```

构建器拒绝覆盖已有文件。使用新的输出目录重建，或传入 `--archive` 检查已生成的归档。交付时使用 Python 3.11.14、Node.js 25.5.0 和 npm 11.8.0。

| 核对项 | SHA-256 |
| --- | --- |
| r22.1 原包 | `1f9085b49a9684fb331f99f83b43466e64c7f9b108369f8ca8a43855b6cf0ef4` |
| r23 交付包 | `f15430281e978893338e337f232ad71d9282bc3399e121e576c87ed02355f578` |
| r23 解压后的 tar | `c4940e12cd0134206ac2879cd3f43f55140fb857b3e53cfba937ffbb4d79ce59` |

压缩库不同可能导致 gzip 的字节不同。离线验证会检查归档结构和解压后的 tar 摘要。分发前还应核对实际压缩包的摘要。

## 构建和验证范围

- [构建器](package.py) 固定 r22.1 原包摘要并核对 r22 安装链。复用上一版前端类型检查和独立的[发布构建入口](../../frontend/scripts/r22-site.mjs)。沿用原站点头像，只包含已验收的 7 个后端应用文件和 58 个有变动的前端文件。
- 保留旧包的启动参数和文件操作方法。在内存中将已核对的 r22.1 原包中的启动脚本及原子文件操作函数填入 [r23 升级模板](templates/upgrade.py.in)，生成独立可用的脚本。构建时不运行旧安装程序。不要直接执行模板。
- [离线测试](test_release.py) 覆盖原包不符、回退、清单或正文被替换、重复和越界文件、损坏归档等情况。校验器核对内容、目录范围、元数据、文本敏感信息规则和升级前后完整清单。
- 发布包有 70 个文件。受管范围由 224 个文件变为 229 个，包含保留的 164 个、替换的 9 个和新增的 56 个文件。撤下 51 个旧静态资源。现场配置、头像、数据库脚本、用户数据、测试和依赖均不随包分发。

## 运维

参阅[现场说明](templates/现场说明.md.in)。使用原部署账号先运行 `bash 一键升级.sh --status`。升级和回退均短暂停服，按切换前的状态恢复各服务。切换过程中若发现异常，保留现场备份，使用同一个 r23 包检查并回退。回退后恢复旧版终审权限，需暂停终审与发布并复核。请勿删除旧版或本次的隐藏安装记录。
