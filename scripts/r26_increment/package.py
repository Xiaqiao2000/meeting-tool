"""Build and offline-verify the original r25 (0028) -> r26 (0028) incremental release package."""
import argparse
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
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
    from scripts.r24_increment.package import compress, frontend_files, lf
finally:
    del sys.path[:2]

RELEASE = "ops-meetings-r26"
BASE_RELEASE = "ops-meetings-r25"
BASE_SIZE = 729521
BASE_ARCHIVE = "f7b3eb26e6def4a37e4a1bf5ba821df0c1700723fbb33e103f208f0acab113f6"
R22_1_ID = "63ab57b506173b58b88782b30f1b9bbf08811a713baaaf5053c34406ad9f50da"
R23_ID = "49071e51c5af388345ee1849dda338b61b6ddbc5628c5025b41394290001a4e9"
R24_ID = "75dd6c88cb9d914d075f10f4b7e04fa0d2fb474e2882e3653f7432f50617cc5b"
R25_ID = "f90ad94ef0c84704425b86ed8519eb78c106c93100d72e6e28cee74ba060433e"
R25_FILES_ID = "7abdc6741ec5344acdd34615de6cddc882f2274cc75ea750f328bc5bad94ed83"
R25_FILE_COUNT = 236
TAR_SHA = "7d974f0d48edc3e0260b2245460777f5e765b637bb6dd1f9e727f36f1239439c"
LIMIT = 8 * 1024 * 1024

BACKEND = {"backend/config/urls.py"} | {
    f"backend/ops/{name}.py"
    for name in (
        "analytics", "incident_report", "jira", "jira_create_api", "jira_verification",
        "projects", "remediation_jira", "system_status", "work_items",
    )
}
SUPPORT = {"一键升级.sh", "upgrade.py", "database.py", "schema.json", "现场说明.md", "delta.json", "SHA256SUMS"}


def read_base(path):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size == BASE_SIZE,
        "需要原始 r25 增量包",
    )
    raw = path.read_bytes()
    require(sha(raw) == BASE_ARCHIVE, "r25 原包摘要不符，请核对 12 月 28 日 17 时 22 分版")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        def read(name):
            return archive.extractfile(f"{BASE_RELEASE}/{name}").read()

        require(sha(read("SHA256SUMS")) == R25_ID, "r25 安装记录不符")
        delta = json.loads(read("delta.json"))
        files = installed(delta, "new")
        require(
            delta["bases"] == {R24_ID: {"r22": R22_ID, "r22_1": R22_1_ID, "r23": R23_ID}}
            and len(files) == R25_FILE_COUNT
            and manifest_id(files) == R25_FILES_ID,
            "r25 基线受管文件不符",
        )
        avatar, = (p for p in files if p.endswith(".jpg"))
        return Baseline(files, avatar, ""), read("一键升级.sh"), read("upgrade.py"), read("schema.json")


def template(name):
    path = HERE / "templates" / (name + ".in")
    require(path.is_file() and path.resolve() == path, f"模板路径错误 {name}")
    return lf(path.read_bytes())


def support(base, manifest_bytes):
    # Use only the file operations from the pinned archive. Never run its installer.
    _, shell, prior, schema_bytes = base
    shell = lf(shell).replace("r25 增量升级".encode(), "r26 增量升级".encode())
    require(b"r26 " in shell and b"! -L database.py" in shell, "启动脚本替换失败")
    helpers = prior[prior.index(b"class PatchError"):prior.index(b"def previous_version(")]
    helpers = lf(helpers).replace(b".r25-", b".r26-")
    script = template("upgrade.py").replace(b"# __FILE_HELPERS__", helpers.rstrip() + b"\n\n")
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
    require(not re.search(rb"(?i)\b(INSERT|UPDATE|DELETE|ALTER|DROP|CREATE|TRUNCATE)\b", db_script),
            "只允许只读数据库核对")
    return {
        "一键升级.sh": shell,
        "upgrade.py": script,
        "database.py": db_script,
        "schema.json": schema_bytes,
        "现场说明.md": template("现场说明.md"),
    }


def allowed(name):
    return name in BACKEND or name == "site/assets/usage.md" or bool(PATCHABLE.fullmatch(name))


def make_manifest(old, target):
    paths = {p for p in old.keys() | target.keys() if old.get(p) != target.get(p)}
    require(BACKEND <= paths and all(map(allowed, paths)), "变更范围超出 r26 允许清单")
    require({p for p in BACKEND if p not in old} == {"backend/ops/jira_verification.py"}
            and BACKEND <= target.keys(), "r26 后端新增或替换范围不符")
    removed = {p for p in paths if p not in target}
    require(all(p.startswith("site/assets/") for p in removed), "仅允许撤下旧版站点静态资源")
    return json.dumps(
        {
            "bases": {R25_ID: {"r22": R22_ID, "r22_1": R22_1_ID, "r23": R23_ID, "r24": R24_ID}},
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

    for name in BACKEND:
        require(actual[name] == sha(lf((ROOT / name).read_bytes())), f"后端与源码不一致 {name}")
    require(b'VERSION = "ops-meetings r26"' in files["delta/backend/ops/system_status.py"].splitlines(),
            "后端版本标记非 ops-meetings r26")
    require(any("r26 · 待办、工单与例会".encode() in v for k, v in files.items() if k.endswith(".js")),
            "前端手册版本标记非 r26")
    require("右侧滚动条".encode() in files["delta/site/assets/usage.md"]
            and any(b".switch-list.scrollable" in v for k, v in files.items() if k.endswith(".css")),
            "缺少会议长列表滚动样式或说明")
    require(not any("/migrations/" in p or p.endswith(".sql") for p in files),
            "r26 禁止分发数据库迁移")
    for name, content in files.items():
        require(b"\r\n" not in content, f"文件含 CRLF 换行符 {name}")
        scan(name, content)
    require(fingerprint == TAR_SHA, "解压后的内容与验收版 r26 不一致，禁止用同一版本替换发布内容")
    return files, fingerprint


def write_delivery(deliver_dir, archive_path, archive_data, files, tar_sha):
    deliver_dir.mkdir(parents=True, exist_ok=False)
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
    (deliver_dir / "现场说明.md").write_bytes(files["现场说明.md"])

    lines = [
        "# OPS 会议工具 r26 增量更新清单",
        "",
        "## 版本与摘要",
        "",
        "| 项目 | 值 |",
        "| --- | --- |",
        f"| 适用基线 | `ops-meetings-r25`（原包 SHA-256 `{BASE_ARCHIVE}`，数据库迁移 `0028_project_sprint_scope` 共 43 条） |",
        f"| 目标版本 | `ops-meetings-r26`（数据库迁移 `0028_project_sprint_scope` 共 43 条） |",
        f"| 交付包文件 | `{archive_path.name}`（{len(archive_data):,} 字节） |",
        f"| 交付包 SHA-256 | `{sha(archive_data)}` |",
        f"| 解压后 tar SHA-256 | `{tar_sha}` |",
        f"| 包内文件总数 | {len(files)} 个（{len(SUPPORT)} 个支持文件 + {len(added) + len(modified)} 个增量内容文件） |",
        f"| 受管文件变化 | {R25_FILE_COUNT} → {len(unchanged) + len(added) + len(modified)} → {R25_FILE_COUNT}（保留 {len(unchanged)}，修改 {len(modified)}，新增 {len(added)}，撤下 {len(removed)}） |",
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
        f"- 原样保留 {len(unchanged)} 个 r25 受管文件（含继承头像资源、现场启动脚本、服务管理、反向代理及未变更模块）。",
        "- 现场配置（`config/app.env`、`config/admin-office.allow`）、附件、数据库业务数据、历史安装记录（`.omt-r22-upgrade`、`.omt-r22.1-upgrade`、`.omt-r23-upgrade`、`.omt-r24-upgrade`、`.omt-r25-upgrade`）均原样保留，不随包分发。",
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
        f"r26 核对通过，{len(files)} 个包内文件（{backend_count} 个后端，{site_count} 个前端，{len(SUPPORT)} 个支持文件）。"
        f"受管文件 {R25_FILE_COUNT} → {total_new} → {R25_FILE_COUNT}（保留 {len(delta['unchanged'])}，修改 {modified}，新增 {added}，撤下 {removed}）。"
    )
    print(f"tar_sha256={tar_sha}")
    print(f"{sha(archive_data)}  {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建或离线核对 r26 增量包")
    parser.add_argument("--base", type=Path, required=True, help="原始 ops-meetings-r25.tar.gz 路径")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="输出压缩包目录（拒绝覆盖同名文件）")
    group.add_argument("--archive", type=Path, help="离线核对已有 ops-meetings-r26.tar.gz")
    parser.add_argument("--deliver", type=Path, help="可选，将摘要、更新清单、现场说明输出到新目录")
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
