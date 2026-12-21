"""Offline r22.1 verifier. The input archives are never installed or extracted."""
import argparse
from dataclasses import dataclass
import io
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

# The original r22 tools use sibling imports when invoked as standalone scripts.
# Share their checksum and privacy rules without changing the frozen r22 build.
sys.path[:0] = [str(ROOT / "scripts/r22_increment"), str(ROOT)]
try:
    from release import checksums, installed, require, sha
    from scripts.r22_increment.verify import scan
finally:
    del sys.path[:2]

RELEASE = "ops-meetings-r22.1"
BASE_SHA = "e9fb945e57258b8b5ae35a3738a069e87e0bbd238db025b5cd4429671d21fe03"
BASE_ID = "ee4ba74dbc971b9a80d192be09b56d543ccd385dbfe81aa95f75067d628953fa"
BASE_FILES = "be05ed14b8567602cbddcc06fc9675d5b5e78ab6dcdf0c69f7fcaca72d462f4e"
SITE_FILES = "18a1951dd204f1390cd07b98f4fa7367c2a5f3e7175e8a970b8ee13f79cdcb2b"
TAR_SHA = "d65eeb65314d3752d0eeb88cef65fbb840889e1b7ae52ac8df77e7a2a79d897e"
MAX_SIZE = 4 * 1024 * 1024
SUPPORT = {"一键升级.sh": "upgrade.sh", "upgrade.py": "upgrade.py", "现场说明.md": "现场说明.md"}
PATCHABLE = re.compile(r"site/(?:index\.html|assets/[A-Za-z0-9_.-]+-[\w-]{8}\.(?:js|css))")


def manifest_id(mapping):
    return sha(json.dumps(mapping, sort_keys=True).encode())


@dataclass(frozen=True)
class Baseline:
    files: dict
    avatar: str
    legacy_dir: str


def read_base(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == 889652, "需要原始 r22 归档")
    raw = path.read_bytes()
    require(sha(raw) == BASE_SHA, "r22 原包 SHA-256 不匹配")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        def read(name):
            return tar.extractfile("ops-meetings-r22/" + name).read()

        require(sha(read("SHA256SUMS")) == BASE_ID, "r22 收据不匹配")
        files = installed(json.loads(read("delta.json")), "new")
        require(len(files) == 223 and manifest_id(files) == BASE_FILES, "r22 受管文件不匹配")
        avatar, = (p for p in files if re.fullmatch(r"site/assets/team-avatars-[\w-]+\.jpg", p))
        legacy, = re.findall(r'for candidate in "\$parent/([a-z0-9-]+)"', read("一键升级.sh").decode())
    return Baseline(files, avatar, legacy)


def support_files(base):
    result = {}
    for name, source in SUPPORT.items():
        path = HERE / "templates" / (source + ".in")
        require(path.is_file() and path.resolve() == path, f"模板路径异常 {name}")
        data = path.read_bytes().replace(b"__OMT_LEGACY_DIR__", base.legacy_dir.encode())
        require(b"__OMT_" not in data, f"存在未处理的模板标记 {name}")
        result[name] = data
    return result


def members(raw):
    files = {}
    prefix = RELEASE + "/"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar:
            name = item.name.removeprefix(prefix)
            path = PurePosixPath(name)
            require(item.name.startswith(prefix) and name and path.as_posix() == name
                    and not path.is_absolute() and ".." not in path.parts and "\\" not in name
                    and name not in files, "路径异常或重复")
            require(item.isfile() and not (item.uid or item.gid or item.uname or item.gname
                    or item.pax_headers or item.linkname or item.mtime), "成员类型或元数据异常")
            require(name in {*SUPPORT, "SHA256SUMS", "delta.json"} or
                    (name.startswith("delta/") and PATCHABLE.fullmatch(name[6:])), "发现非前端增量")
            require(item.mode == (0o755 if name == "一键升级.sh" else 0o644), "归档权限异常")
            require(0 <= item.size <= len(raw), "成员大小异常")
            files[name] = tar.extractfile(item).read()
    require(list(files) == sorted(files) and len(files) == 88, "成员数量或顺序异常")
    return files


def check_payload(files, base):
    require(files.get("SHA256SUMS") == checksums(files), "文件校验清单异常")
    for name, content in support_files(base).items():
        require(files.get(name) == content, f"脚本或说明与模板不符 {name}")
    delta = json.loads(files["delta.json"])
    require(set(delta) == {"bases", "old", "new", "unchanged"} and delta["bases"] == {BASE_ID: {}}
            and installed(delta, "old") == base.files, "r22 安装基线错误")
    require(delta["old"].keys() == delta["new"].keys() and not delta["old"].keys() & delta["unchanged"].keys(),
            "增量清单交叉或漏项")
    target = installed(delta, "new")
    changed = {p for p in base.files.keys() | target.keys() if base.files.get(p) != target.get(p)}
    require(len(changed) == 164 and changed == delta["new"].keys() and
            all(PATCHABLE.fullmatch(p) for p in changed), "非前端增量或范围不符")
    require(delta["unchanged"] == {p: h for p, h in base.files.items() if p not in changed}, "保留文件不匹配")
    site = {p: h for p, h in target.items() if p.startswith("site/")}
    require(len(target) == 224 and len(site) == 87 and manifest_id(site) == SITE_FILES,
            "前端与已验证的 r22.1 构建不一致")
    payload = {name[6:]: sha(value) for name, value in files.items() if name.startswith("delta/")}
    require(len(payload) == 83 and payload == {p: target[p] for p in changed if p in target}, "增量内容异常")
    restored = base.files.copy()
    for side, expected in (("new", target), ("old", base.files)):
        for name, value in delta[side].items():
            if value is None:
                restored.pop(name)
            else:
                restored[name] = value
        require(restored == expected, "升级或回退后清单不匹配")
    for name, data in files.items():
        scan(name, data)


def verify(data, base):
    require(len(data) <= MAX_SIZE and data[:10] == bytes.fromhex("1f8b08000000000002ff"), "gzip 头或长度异常")
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(data, MAX_SIZE + 1)
    require(len(raw) <= MAX_SIZE and stream.eof and not stream.unused_data, "压缩数据异常、超限或有尾随数据")
    check_payload(members(raw), base)
    require(sha(raw) == TAR_SHA, "内容与交付的 r22.1 补丁不同")
    print("r22.1 校验通过，88 个包内文件，83 个前端增量文件，受管文件 223 → 224 → 223。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="离线校验 r22.1 前端补丁")
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(args.archive.is_file() and args.archive.stat().st_size <= MAX_SIZE, "文件不存在或过大")
        data = args.archive.read_bytes()
        verify(data, read_base(args.base))
        print(f"{sha(data)}  {args.archive}")
    except (UnicodeError, KeyError, TypeError, AttributeError, tarfile.TarError, zlib.error):
        parser.exit(1, "校验失败，归档内容或格式异常。\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"校验失败，{exc}\n")
