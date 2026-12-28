# OPS 会议工具 r25

仅接受 12 月 28 日 10 时 50 分版 r24 原始包，归档和安装记录均按摘要核对。数据库在升级及回退时保持 0028。范围与现场流程见 [现场说明](templates/现场说明.md.in)。

在干净的 LF 源码目录中，用项目的 Python 3.11 环境和锁定的前端依赖执行下列命令。BASE 指向原始 r24 压缩包，OUT 为新建交付目录。

```bash
(cd frontend && npm ci && node --test tests/*.test.mjs)
python scripts/r25_increment/package.py --base "$BASE" --out "$OUT" --deliver "$OUT/docs"
python scripts/r25_increment/package.py --base "$BASE" --archive "$OUT/ops-meetings-r25.tar.gz"
python scripts/r25_increment/test_lifecycle.py --base "$BASE" --archive "$OUT/ops-meetings-r25.tar.gz"
```

复用前版前端构建和文本检查。生产构建包含类型检查。校验器核对 r24 受管文件、允许发布的 9 个后端模块、前端资源、安装脚本、数据库只读检查、隐私规则和验收版 tar 摘要。保留原包、收据和现有配置。后续修改应使用新版本号和匹配的测试基线。

生命周期测试需在非 root 的 POSIX 环境运行，模拟服务与数据库，使用临时文件和真实文件锁。现场交付前还需在隔离的麒麟 ARM64 与 MySQL 8.0 上验证安装和回退。
