# OPS 会议工具 r26

从 2026 年 12 月 28 日交付的 r25 升级。归档摘要、r22 至 r25 的收据链及 236 个受管文件均须匹配。数据库保持 0028。[现场说明](templates/现场说明.md.in)列出了核对、安装与回退步骤。

在干净的 LF 源码副本中使用 Python 3.11、项目已有依赖和锁定的前端依赖。BASE 指向原始 r25 压缩包，OUT 是新建的输出目录。

```bash
(cd frontend && npm ci && node --test tests/*.test.mjs)
python scripts/r26_increment/package.py --base "$BASE" --out "$OUT" --deliver "$OUT/docs"
python scripts/r26_increment/package.py --base "$BASE" --archive "$OUT/ops-meetings-r26.tar.gz"
python scripts/r26_increment/test_lifecycle.py --base "$BASE" --archive "$OUT/ops-meetings-r26.tar.gz"
```

构建复用已有前端工具和隐私检查，仅允许 10 个指定后端模块及变更的站点文件。打包器独立核对验收版 tar 摘要和前后端版本。数据库检查只读，头像沿用原安装文件。生命周期测试使用非 root POSIX 环境、真实文件与文件锁、模拟服务与只读数据库。交付前在隔离的麒麟 ARM64 和 MySQL 8.0 环境完成实装及回退验证。后续发布须使用新的版本号和基线。
