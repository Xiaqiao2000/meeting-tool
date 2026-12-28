"""Build and offline-verify the r23 (0026) -> r24 (0028) incremental release package."""
import argparse
import gzip
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

sys.path[:0] = [str(ROOT / "scripts/r22_1_increment"), str(ROOT)]
try:
    from verify import (
        BASE_ID as R22_ID,
        PATCHABLE,
        Baseline,
        checksums,
        installed,
        manifest_id,
        require,
        scan,
        sha,
    )
    from scripts.r24_increment.schema_plan import MIGRATIONS, dba_sql, schema_plan
finally:
    del sys.path[:2]

RELEASE = "ops-meetings-r24"
BASE_RELEASE = "ops-meetings-r23"
BASE_SIZE = 786534
BASE_ARCHIVE = "f5f220fa363588bd017587030c5e437d16d282215b42b34eaca152708c93f4ac"
R22_1_ID = "63ab57b506173b58b88782b30f1b9bbf08811a713baaaf5053c34406ad9f50da"
R23_ID = "49071e51c5af388345ee1849dda338b61b6ddbc5628c5025b41394290001a4e9"
R23_FILES_ID = "1997a55d2b111dfc46a95038d3e457eb4f396b4774baa99ffed59b610a3f6171"
R23_FILE_COUNT = 229
LIMIT = 8 * 1024 * 1024

BACKEND = {
    "backend/config/public_urls.py",
    "backend/config/urls.py",
    "backend/ops/assistant_navigation.py",
    "backend/ops/events.py",
    "backend/ops/http.py",
    "backend/ops/incident_report.py",
    "backend/ops/jira.py",
    "backend/ops/jira_create_api.py",
    "backend/ops/models.py",
    "backend/ops/projects.py",
    "backend/ops/read.py",
    "backend/ops/remediation.py",
    "backend/ops/sprints.py",
    "backend/ops/system_catalog.py",
    "backend/ops/system_status.py",
    "backend/ops/migrations/0027_project_sprint.py",
    "backend/ops/migrations/0028_project_sprint_scope.py",
}
SUPPORT = {
    "一键升级.sh",
    "upgrade.py",
    "database.py",
    "schema.json",
    "r24_升级.sql",
    "r24_回滚.sql",
    "DBA执行步骤.md",
    "现场说明.md",
    "delta.json",
    "SHA256SUMS",
}


def lf(data):
    return re.sub(rb"\r+\n", b"\n", data)


def read_base(path):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size == BASE_SIZE,
        "需要原始 r23 增量包",
    )
    raw = path.read_bytes()
    require(sha(raw) == BASE_ARCHIVE, "r23 原包摘要不符")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        def read(name):
            return archive.extractfile(f"{BASE_RELEASE}/{name}").read()

        require(sha(read("SHA256SUMS")) == R23_ID, "r23 安装记录不符")
        delta = json.loads(read("delta.json"))
        files = installed(delta, "new")
        require(
            delta["bases"] == {R22_1_ID: {"previous": R22_ID}}
            and len(files) == R23_FILE_COUNT
            and manifest_id(files) == R23_FILES_ID,
            "r23 基线受管文件不符",
        )
        avatar, = (p for p in files if p.endswith(".jpg"))
        return Baseline(files, avatar, ""), read("一键升级.sh"), read("upgrade.py")


def template(name):
    path = HERE / "templates" / (name + ".in")
    require(path.is_file() and path.resolve() == path, f"模板路径错误 {name}")
    return lf(path.read_bytes())


def frontend_files(base):
    frontend = ROOT / "frontend"
    require((frontend / "node_modules/vite").is_dir(), "请先在 frontend 目录执行 npm ci")
    for src_file in [frontend / "index.html", *(frontend / "src").rglob("*")]:
        if src_file.is_file() and src_file.suffix in {".html", ".vue", ".ts", ".js", ".css", ".md", ".json"}:
            require(
                b"\r\n" not in src_file.read_bytes(),
                "前端源码含 CRLF 换行符（会影响 Vue scoped CSS 哈希）；"
                f"请用 git -c core.autocrlf=false 检出干净 LF 副本后构建：{src_file.relative_to(ROOT).as_posix()}",
            )
    npm_bin = shutil.which("npm")
    node_bin = shutil.which("node")
    require(bool(npm_bin and node_bin), "未找到 node 或 npm 可执行程序")
    with tempfile.TemporaryDirectory(prefix="r24-site-") as temp:
        out = Path(temp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
        subprocess.run([npm_bin, "run", "typecheck"], cwd=frontend, env=env, check=True)
        subprocess.run(
            [node_bin, "scripts/r22-site.mjs", str(out), base.avatar.removeprefix("site/")],
            cwd=frontend,
            env=env,
            check=True,
        )
        files = {}
        for path in out.rglob("*"):
            require(not path.is_symlink(), "前端构建目录含符号链接")
            if path.is_file():
                name = "site/" + path.relative_to(out).as_posix()
                require(
                    PATCHABLE.fullmatch(name) or name == "site/assets/usage.md",
                    f"前端构建产物超出范围 {name}",
                )
                files[name] = lf(path.read_bytes())
        return files


def support(base, manifest_bytes):
    # Reuse the pinned r23 launcher and atomic file helpers as source text only.
    _, shell, prior = base
    shell = lf(shell).replace("r23 增量升级".encode(), "r24 增量升级".encode())
    shell = shell.replace(
        b"! -L upgrade.py ]]",
        b"! -L upgrade.py && ! -L database.py && ! -L schema.json ]]",
    )
    require(b"r24 " in shell and b"! -L database.py" in shell, "启动脚本替换失败")

    helpers = (
        prior[prior.index(b"class PatchError"):prior.index(b"def previous_version(")]
    )
    helpers = lf(helpers).replace(b".r23-", b".r24-")
    script = template("upgrade.py").replace(b"# __FILE_HELPERS__", helpers.rstrip(b"\n"))
    script = script.replace(b"__MANIFEST_SHA__", sha(manifest_bytes).encode())
    require(
        b"class PatchError" in script
        and b"def switch(" in script
        and b"# __FILE_HELPERS__" not in script
        and b"__MANIFEST_SHA__" not in script,
        "升级脚本模板未完整展开",
    )
    compile(script, "upgrade.py", "exec")
    db_script = template("database.py")
    compile(db_script, "database.py", "exec")
    schema_bytes = (
        json.dumps(schema_plan(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    return {
        "一键升级.sh": shell,
        "upgrade.py": script,
        "database.py": db_script,
        "schema.json": schema_bytes,
        "r24_升级.sql": lf(dba_sql(down=False)),
        "r24_回滚.sql": lf(dba_sql(down=True)),
        "DBA执行步骤.md": template("DBA执行步骤.md"),
        "现场说明.md": template("现场说明.md"),
    }


def allowed(name):
    return name in BACKEND or name == "site/assets/usage.md" or bool(PATCHABLE.fullmatch(name))


def make_manifest(old, target):
    paths = {p for p in old.keys() | target.keys() if old.get(p) != target.get(p)}
    require(BACKEND <= paths and all(map(allowed, paths)), "变更范围超出 r24 允许清单")
    removed = {p for p in paths if p not in target}
    require(all(p.startswith("site/assets/") for p in removed), "仅允许撤下旧版站点静态资源")
    return json.dumps(
        {
            "bases": {R23_ID: {"r22": R22_ID, "r22_1": R22_1_ID}},
            "old": {p: old.get(p) for p in paths},
            "new": {p: target.get(p) for p in paths},
            "unchanged": {p: h for p, h in old.items() if p not in paths},
        },
        sort_keys=True,
        indent=2,
        ensure_ascii=True,
    ).encode("ascii")


def payload(base):
    source = base[0]
    content = frontend_files(source)
    require(source.avatar not in content, "不得重新分发继承的头像文件")
    for name in sorted(BACKEND):
        path = ROOT / name
        require(path.resolve() == path and path.is_file(), f"后端文件来源异常 {name}")
        content[name] = lf(path.read_bytes())
    old = source.files
    target = {p: h for p, h in old.items() if not p.startswith("site/") or p == source.avatar}
    target.update({p: sha(value) for p, value in content.items()})
    delta = make_manifest(old, target)
    files = support(base, delta)
    files["delta.json"] = delta
    files.update({"delta/" + p: data for p, data in content.items() if target[p] != old.get(p)})
    files["SHA256SUMS"] = checksums(files)
    return files


def tar_bytes(files):
    stream = io.BytesIO()
    with tarfile.open(mode="w", fileobj=stream, format=tarfile.GNU_FORMAT) as tar:
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo(RELEASE + "/" + name)
            item.mode = 0o755 if name == "一键升级.sh" else 0o644
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    return stream.getvalue()


def compress(raw):
    stream = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=stream, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(raw)
    return stream.getvalue()


def members(data):
    require(
        len(data) <= LIMIT and data[:10] == bytes.fromhex("1f8b08000000000002ff"),
        "gzip 文件头或长度异常",
    )
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(data, LIMIT + 1)
    require(len(raw) <= LIMIT and stream.eof and not stream.unused_data, "压缩包不完整、超限或有尾随数据")
    files = {}
    prefix = RELEASE + "/"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar:
            name = item.name.removeprefix(prefix)
            path = PurePosixPath(name)
            require(
                item.name.startswith(prefix)
                and name
                and path.as_posix() == name
                and not path.is_absolute()
                and ".." not in path.parts
                and "\\" not in name
                and item.type == tarfile.REGTYPE
                and name not in files
                and 0 < item.size <= len(raw)
                and not item.pax_headers
                and not item.sparse,
                "发现异常或重复的归档成员",
            )
            require(
                name in SUPPORT or (name.startswith("delta/") and allowed(name[6:])),
                f"文件超出发布范围 {name}",
            )
            files[name] = tar.extractfile(item).read()
    # Re-encoding verifies sorted order, permissions, zero mtime, owners, and tar padding.
    require(SUPPORT <= files.keys() and raw == tar_bytes(files), "包内支持文件缺失或归档格式异常")
    return files, sha(raw)


def verify(data, base):
    files, fingerprint = members(data)
    require(files["SHA256SUMS"] == checksums(files), "文件摘要不匹配")
    delta = json.loads(files["delta.json"])
    old = base[0].files
    target = installed(delta, "new")
    require(
        installed(delta, "old") == old
        and delta["old"].keys() == delta["new"].keys()
        and delta["old"].keys().isdisjoint(delta["unchanged"])
        and files["delta.json"] == make_manifest(old, target),
        "升级清单不匹配",
    )
    require(
        base[0].avatar in delta["unchanged"] and ("delta/" + base[0].avatar) not in files,
        "不得替换或打包继承的头像资源",
    )
    for name, expected in support(base, files["delta.json"]).items():
        require(files[name] == expected, f"支持文件与模板不符 {name}")
    actual = {p[6:]: sha(v) for p, v in files.items() if p.startswith("delta/")}
    require(actual == {p: h for p, h in delta["new"].items() if h}, "增量内容与清单不符")
    state = old.copy()
    for side, expected in (("new", target), ("old", old)):
        for name, value in delta[side].items():
            if value is None:
                state.pop(name)
            else:
                state[name] = value
        require(state == expected, "升级或回退清单校验失败")

    # Verify version markers, migrations, and SQL safety guards.
    status_py = files.get("delta/backend/ops/system_status.py", b"")
    require(b'VERSION = "ops-meetings r24"' in status_py.splitlines(), "后端版本标记非 ops-meetings r24")
    require(
        any("r24 · 待办、工单与例会".encode("utf-8") in v for k, v in files.items() if k.endswith(".js")),
        "前端手册版本标记非 r24",
    )
    for mig in MIGRATIONS:
        require(f"delta/backend/ops/migrations/{mig}.py" in files, f"缺少迁移文件 {mig}")
    up_sql, down_sql = files["r24_升级.sql"], files["r24_回滚.sql"]
    require(
        up_sql.count(b"ADD COLUMN") == 3
        and b"DROP COLUMN" not in up_sql
        and b"R24_SCHEMA_OK" in up_sql
        and down_sql.count(b"DROP COLUMN") == 3
        and b"ADD COLUMN" not in down_sql
        and b"R24_STOP_KEEP_R24_DATA" in down_sql
        and b"R23_SCHEMA_OK" in down_sql
        and b"GET_LOCK" in up_sql
        and b"GET_LOCK" in down_sql
        and not any(w in up_sql + down_sql for w in (b"DROP TABLE", b"DELETE FROM", b"TRUNCATE")),
        "数据库 SQL 保护规则检查失败",
    )
    for name, content in files.items():
        require(b"\r\n" not in content, f"文件含 CRLF 换行符 {name}")
        scan(name, content)
    return files, fingerprint


def write_delivery(deliver_dir, archive_path, archive_data, files, tar_sha):
    deliver_dir.mkdir(parents=True, exist_ok=True)
    delta = json.loads(files["delta.json"])
    old_map, new_map, unchanged = delta["old"], delta["new"], delta["unchanged"]
    added = sorted(p for p, h in new_map.items() if h is not None and old_map.get(p) is None)
    modified = sorted(p for p, h in new_map.items() if h is not None and old_map.get(p) is not None)
    removed = sorted(p for p, h in new_map.items() if h is None)
    backend_added = [p for p in added if p.startswith("backend/")]
    backend_modified = [p for p in modified if p.startswith("backend/")]
    site_added = [p for p in added if p.startswith("site/")]
    site_modified = [p for p in modified if p.startswith("site/")]
    site_removed = [p for p in removed if p.startswith("site/")]

    (deliver_dir / f"{RELEASE}.tar.gz.sha256").write_text(
        f"{sha(archive_data)}  {archive_path.name}\n", encoding="utf-8", newline="\n"
    )
    for name in ("现场说明.md", "DBA执行步骤.md", "r24_升级.sql", "r24_回滚.sql"):
        (deliver_dir / name).write_bytes(files[name])

    lines = [
        "# OPS 会议工具 r24 增量更新清单",
        "",
        "## 版本与摘要",
        "",
        "| 项目 | 值 |",
        "| --- | --- |",
        f"| 适用基线 | `ops-meetings-r23`（原包 SHA-256: `{BASE_ARCHIVE}`，数据库迁移 `0026_incident_system` 共 41 条） |",
        f"| 目标版本 | `ops-meetings-r24`（数据库迁移 `0028_project_sprint_scope` 共 43 条） |",
        f"| 交付包文件 | `{archive_path.name}`（{len(archive_data):,} 字节） |",
        f"| 交付包 SHA-256 | `{sha(archive_data)}` |",
        f"| 解压后 tar SHA-256 | `{tar_sha}` |",
        f"| 包内文件总数 | {len(files)} 个（10 个升级/DBA 支持文件 + {len(added) + len(modified)} 个增量内容文件） |",
        f"| 受管文件变化 | {R23_FILE_COUNT} → {len(unchanged) + len(added) + len(modified)} → {R23_FILE_COUNT}（保留 {len(unchanged)}，修改 {len(modified)}，新增 {len(added)}，撤下 {len(removed)}） |",
        "",
        "## 后端变更（共 " + str(len(backend_added) + len(backend_modified)) + " 个）",
        "",
        f"### 新增后端文件（{len(backend_added)} 个）",
        *[f"- `{p}`" for p in backend_added],
        "",
        f"### 修改后端文件（{len(backend_modified)} 个）",
        *[f"- `{p}`" for p in backend_modified],
        "",
        "## 前端变更（新增 " + str(len(site_added)) + "、修改 " + str(len(site_modified)) + "、撤下 " + str(len(site_removed)) + "）",
        "",
        f"### 修改前端文件（{len(site_modified)} 个）",
        *[f"- `{p}`" for p in site_modified],
        "",
        f"### 新增前端文件（{len(site_added)} 个）",
        *[f"- `{p}`" for p in site_added],
        "",
        f"### 撤下旧版前端静态资源（{len(site_removed)} 个）",
        *[f"- `{p}`" for p in site_removed],
        "",
        "## 保留项说明",
        "",
        f"- 原样保留 {len(unchanged)} 个 r23 受管文件（含继承头像资源、现场启动脚本、服务管理、反向代理及未变更模块）。",
        "- 现场配置（`config/app.env`、`config/admin-office.allow`）、附件、数据库业务数据、历史安装记录（`.omt-r22-upgrade`、`.omt-r22.1-upgrade`、`.omt-r23-upgrade`）均原样保留，不随包分发。",
        "",
    ]
    (deliver_dir / "更新清单.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def build(base, out):
    path = out / (RELEASE + ".tar.gz")
    require(not path.exists() and not path.is_symlink(), "输出文件已存在，请使用其他目录")
    data = compress(tar_bytes(payload(base)))
    files, tar_sha = verify(data, base)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=out, prefix=".building-", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.link(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return data, path, files, tar_sha


def summarize(files, tar_sha, archive_data, path):
    delta = json.loads(files["delta.json"])
    added = sum(1 for p, h in delta["new"].items() if h is not None and delta["old"].get(p) is None)
    modified = sum(1 for p, h in delta["new"].items() if h is not None and delta["old"].get(p) is not None)
    removed = sum(1 for h in delta["new"].values() if h is None)
    total_new = len(delta["unchanged"]) + added + modified
    backend_count = sum(1 for p, h in delta["new"].items() if h and p.startswith("backend/"))
    site_count = sum(1 for p, h in delta["new"].items() if h and p.startswith("site/"))
    print(
        f"r24 核对通过：{len(files)} 个包内文件（{backend_count} 个后端，{site_count} 个前端，{len(SUPPORT)} 个支持文件）。"
        f"受管文件 {R23_FILE_COUNT} → {total_new} → {R23_FILE_COUNT}（保留 {len(delta['unchanged'])}，修改 {modified}，新增 {added}，撤下 {removed}）。"
    )
    print(f"tar_sha256={tar_sha}")
    print(f"{sha(archive_data)}  {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建或离线核对 r24 增量包")
    parser.add_argument("--base", type=Path, required=True, help="原始 ops-meetings-r23.tar.gz 路径")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="输出压缩包目录（拒绝覆盖同名文件）")
    group.add_argument("--archive", type=Path, help="离线核对已有 ops-meetings-r24.tar.gz")
    parser.add_argument("--deliver", type=Path, help="可选：输出 SHA256、更新清单、现场说明、DBA 材料到指定目录")
    args = parser.parse_args()
    try:
        source = read_base(args.base)
        if args.out:
            data, path, files, tar_sha = build(source, args.out)
        else:
            path = args.archive
            require(path.is_file() and path.stat().st_size <= LIMIT, "归档缺失或过大")
            data = path.read_bytes()
            files, tar_sha = verify(data, source)
        if args.deliver:
            write_delivery(args.deliver, path, data, files, tar_sha)
        summarize(files, tar_sha, data, path)
    except (UnicodeError, KeyError, TypeError, AttributeError, tarfile.TarError, zlib.error) as exc:
        parser.exit(1, f"校验失败，归档内容或格式异常：{exc}\n")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"操作失败，{exc}\n")
