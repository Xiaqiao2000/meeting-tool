"""Build and verify the offline r22.1 to r23 application delta."""
import argparse
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# Reuse the frozen r22.1 release build, including its inherited image and privacy checks.
sys.path[:0] = [str(ROOT / "scripts/r22_1_increment"), str(ROOT)]
try:
    from verify import (
        BASE_ID, PATCHABLE, Baseline, checksums, installed, manifest_id, require, scan, sha,
    )
    from scripts.r22_1_increment.build import frontend_files
finally:
    del sys.path[:2]

RELEASE = "ops-meetings-r23"
BASE_ARCHIVE = "1f9085b49a9684fb331f99f83b43466e64c7f9b108369f8ca8a43855b6cf0ef4"
PATCH_ID = "63ab57b506173b58b88782b30f1b9bbf08811a713baaaf5053c34406ad9f50da"
START = "2d90bb824d094dded583dbd3ca29eaaab99cbe019060ef40320a833f54d10649"
TARGET = "1997a55d2b111dfc46a95038d3e457eb4f396b4774baa99ffed59b610a3f6171"
TAR_SHA = "813ffdd525cd8f3641ce2d950010d584796949eb8248931634d8754f3443e91a"
LIMIT = 6 * 1024 * 1024
BACKEND = {
    "backend/config/urls.py", "backend/ops/analytics.py", "backend/ops/incident_report.py",
    "backend/ops/meetings.py", "backend/ops/read.py", "backend/ops/remediation.py",
    "backend/ops/remediation_jira.py", "backend/ops/system_status.py",
}
SUPPORT = {"upgrade.py", "一键升级.sh", "现场说明.md", "delta.json", "SHA256SUMS"}


def read_base(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == 720818, "需要原始 r22.1 包")
    raw = path.read_bytes()
    require(sha(raw) == BASE_ARCHIVE, "r22.1 原包摘要不符")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        def read(name):
            return archive.extractfile("ops-meetings-r22.1/" + name).read()

        require(sha(read("SHA256SUMS")) == PATCH_ID, "r22.1 安装记录不符")
        delta = json.loads(read("delta.json"))
        files = installed(delta, "new")
        require(delta["bases"] == {BASE_ID: {}} and len(files) == 224 and manifest_id(files) == START,
                "r22.1 基线文件不符")
        avatar, = (p for p in files if p.endswith(".jpg"))
        return Baseline(files, avatar, ""), read("一键升级.sh"), read("upgrade.py")


def template(name):
    path = HERE / "templates" / (name + ".in")
    require(path.is_file() and path.resolve() == path, "模板路径错误")
    return path.read_bytes()


def support(base, manifest):
    # The exact signed-off archive is pinned above. Reuse its shell launcher and
    # pure file helpers as source text, without running or extracting the old patch.
    _, shell, prior = base
    shell = shell.replace("r22.1 前端补丁".encode(), "r23 增量升级".encode())
    helpers = (prior[prior.index(b"class PatchError"):prior.index(b"def prepare(")]
               + prior[prior.index(b"def switch("):prior.index(b"def cleanup_scratch(")])
    script = template("upgrade.py").replace(b"# __FILE_HELPERS__", helpers.replace(b".r22.1-", b".r23-"))
    script = script.replace(b"__MANIFEST_SHA__", sha(manifest).encode())
    require(b"class PatchError" in script and b"def switch(" in script and b"__MANIFEST_SHA__" not in script,
            "升级脚本模板未完整展开")
    compile(script, "upgrade.py", "exec")
    return {"一键升级.sh": shell, "upgrade.py": script, "现场说明.md": template("现场说明.md")}


def allowed(name):
    return name in BACKEND or name == "site/assets/usage.md" or bool(PATCHABLE.fullmatch(name))


def manifest(old, target):
    require(len(target) == 229 and manifest_id(target) == TARGET, "目标文件与已验收的 r23 不一致")
    paths = {p for p in old.keys() | target.keys() if old.get(p) != target.get(p)}
    require(len(paths) == 117 and BACKEND <= paths and all(map(allowed, paths)), "变更范围超出 r23 清单")
    return json.dumps({
        "bases": {PATCH_ID: {"previous": BASE_ID}},
        "old": {p: old.get(p) for p in paths},
        "new": {p: target.get(p) for p in paths},
        "unchanged": {p: h for p, h in old.items() if p not in paths},
    }, sort_keys=True, indent=2, ensure_ascii=True).encode()


def payload(base):
    source = base[0]
    content = frontend_files(source)
    require(source.avatar not in content, "不能重新分发头像文件")
    for name in BACKEND:
        path = ROOT / name
        require(path.resolve() == path and path.is_file(), "后端文件来源异常")
        content[name] = path.read_bytes()
    old = source.files
    target = {p: h for p, h in old.items() if not p.startswith("site/") or p == source.avatar}
    target.update({p: sha(value) for p, value in content.items()})
    delta = manifest(old, target)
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
    require(len(data) <= LIMIT and data[:10] == bytes.fromhex("1f8b08000000000002ff"), "gzip 文件头或长度异常")
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(data, LIMIT + 1)
    require(len(raw) <= LIMIT and stream.eof and not stream.unused_data, "压缩包不完整、超限或有尾随数据")
    files = {}
    prefix = RELEASE + "/"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar:
            name = item.name.removeprefix(prefix)
            require(item.name.startswith(prefix) and item.type == tarfile.REGTYPE and name not in files
                    and 0 < item.size <= len(raw) and not item.pax_headers and not item.sparse,
                    "发现异常或重复的归档成员")
            require(name in SUPPORT or name.startswith("delta/") and allowed(name[6:]), "文件超出发布范围")
            files[name] = tar.extractfile(item).read()
    # Re-encoding also verifies modes, timestamps, owners, ordering and all padding.
    require(len(files) == 71 and SUPPORT <= files.keys() and raw == tar_bytes(files), "包内文件数量或格式异常")
    return files, sha(raw)


def verify(data, base):
    files, fingerprint = members(data)
    require(files["SHA256SUMS"] == checksums(files), "文件摘要不匹配")
    delta = json.loads(files["delta.json"])
    old = base[0].files
    target = installed(delta, "new")
    require(installed(delta, "old") == old and files["delta.json"] == manifest(old, target), "升级清单不匹配")
    for name, expected in support(base, files["delta.json"]).items():
        require(files[name] == expected, "脚本或说明与模板不符")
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
    for name, content in files.items():
        scan(name, content)
    require(fingerprint == TAR_SHA, "归档与已验收的 r23 包不一致")
    return files


def build(base, out):
    path = out / (RELEASE + ".tar.gz")
    require(not path.exists() and not path.is_symlink(), "输出文件已存在，请使用其他目录")
    data = compress(tar_bytes(payload(base)))
    verify(data, base)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out, prefix=".building-") as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
    return data, path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建或离线核对 r23 增量包")
    parser.add_argument("--base", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path)
    group.add_argument("--archive", type=Path)
    args = parser.parse_args()
    try:
        source = read_base(args.base)
        if args.out:
            data, path = build(source, args.out)
        else:
            path = args.archive
            require(path.is_file() and path.stat().st_size <= LIMIT, "归档缺失或过大")
            data = path.read_bytes()
            verify(data, source)
        print("r23 核对通过，8 个后端文件，58 个前端文件，5 个升级支持文件。受管文件 224 → 229 → 224。")
        print(f"{sha(data)}  {path}")
    except (UnicodeError, KeyError, TypeError, AttributeError, tarfile.TarError, zlib.error):
        parser.exit(1, "校验失败，归档内容或格式异常。\n")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"操作失败，{exc}\n")
