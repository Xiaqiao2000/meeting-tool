"""Verify the r22 delta offline. Nothing is extracted into an installation."""
import argparse
import html
import io
from ipaddress import IPv6Address
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
import zlib

from release import (
    BASE_RECEIPT, LOOPBACK_V4, LOOPBACK_V6, RELEASE, checksums, installed, read_base,
    require, sha, support_files,
)
from schema_plan import MIGRATIONS, TARGET

# Pin the reviewed payload independently of the checksums carried by the candidate.
# A different compression library can still produce the same underlying tar.
TAR_SHA = "64b6aabaa1722685104681ec70f37bcae76bb3164169d398d82efe0b686ea57d"
MAX_SIZE = 4 * 1024 * 1024
HOSTS = {"www.w3.org", "www.baidu.com", "vuejs.org", "localhost"}
RULES = {
    "邮箱": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    "电话号码": r"(?<!\d)(?:\+?86[- ]?)?(?:1[3-9]\d[- ]?\d{4}[- ]?\d{4}|0\d{2,3}[- ]?\d{7,8})(?!\d)",
    "本机目录": r"(?i)/(?:Users|home|Volumes|private/var|appdata|root)/",
    "IPv4": r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])",
    "凭据": (
        r"(?im)-----BEGIN [^-]*PRIVATE KEY|(?:sk-|ghp_)\w{18,}|(?<![a-z0-9_])(?:sk-|gh[pousr]_|glpat-)[\w-]{16,}|"
        r"(?:Bearer|Basic)\s+[a-z0-9/+=._-]{12,}|"
        r"^\s*(?:export\s+)?\w*(?:password|token|secret(?:_key)?|api_key)=[\w+/=.-]{6,}$|"
        r"""(?:[{,]\s*["']\w*(?:password|token|secret(?:_key)?|api_key)["']\s*:"""
        r"""|(?:password|token|secret(?:_key)?|api_key)\s*[=:])\s*["'][^"'\r\n]{5,}["']"""
    ),
}


def scan(name, data):
    """Check release text without logging candidate values."""
    require(not re.search(r"(?i)(?:^|/)(?:\.|test|seed_preview)|\.(env|pem|sqlite|log|map|pyc)$", name),
            "发现不应发布的文件")
    text = html.unescape(name + "\n" + data.decode())
    if name == "delta/backend/config/gunicorn_public.py":
        for allowed in (f'bind = "{LOOPBACK_V4}:"', f'forwarded_allow_ips = "{LOOPBACK_V4}"'):
            require(text.count(allowed) == 1, "公开入口监听或代理地址不匹配")
            text = text.replace(allowed, "")
    elif name == "delta/backend/ops/jira_client.py":
        allowed = f'parsed.hostname not in ("localhost", "{LOOPBACK_V4}", "{LOOPBACK_V6}")'
        require(text.count(allowed) == 1, "Jira 直连地址限制不匹配")
        text = text.replace(allowed, "")
    for label, rule in RULES.items():
        # A phone-shaped substring inside a verified digest is not a contact record.
        searchable = text
        if label == "电话号码" and name.endswith((".sql", ".json", "SHA256SUMS")):
            searchable = re.sub(r"(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])", "", text)
        require(not re.search(rule, searchable), f"{name} 命中{label}规则")
    require(set(re.findall(r"(?i)https?://([\w.-]+)", text)) <= HOSTS, f"{name} 含未批准的地址")
    # The time parser and CSS pseudo-elements use double colons as syntax.
    if name == "delta/backend/ops/incident_report.py":
        text = text.replace(r"(?::\d{2})?", "")
    elif name.endswith(".js"):
        text = text.replace(r"(?::[0-5]\d)?", "")
    elif name.endswith(".css"):
        text = text.replace("::-webkit-", "")
    for candidate in re.findall(r"(?<![\w:])(?:[\da-fA-F]{0,4}:){2,7}[\da-fA-F]{0,4}(?![\w:])", text):
        try:
            IPv6Address(candidate)
        except ValueError:
            continue
        raise ValueError(f"{name} 命中 IPv6 规则")


def members(raw):
    files = {}
    prefix = RELEASE + "/"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar:
            name = item.name.removeprefix(prefix)
            path = PurePosixPath(name)
            require(item.name.startswith(prefix) and name and path.as_posix() == name
                    and not path.is_absolute() and ".." not in path.parts and "\\" not in name
                    and name not in files, "压缩包路径异常或重复")
            require(item.isfile() and not (item.uname or item.gname or item.uid or item.gid
                    or item.pax_headers or item.linkname or item.mtime), "压缩包成员或元数据异常")
            require(item.mode == (0o755 if name == "一键升级.sh" else 0o644), "文件权限异常")
            require(0 <= item.size <= len(raw), "文件大小异常")
            files[name] = tar.extractfile(item).read()
    require(list(files) == sorted(files) and len(files) == 95, "文件数或顺序不匹配")
    return files


def check_payload(files, base):
    require(files.get("SHA256SUMS") == checksums(files), "包内文件校验失败")
    support = support_files(base)
    extras = {n for n in files if not n.startswith("delta/")}
    require(extras == set(support) | {"delta.json", "SHA256SUMS"}, "附带文件清单不匹配")
    require(all(files[n] == data for n, data in support.items()), "脚本、SQL 或说明与模板不匹配")
    delta = json.loads(files["delta.json"])
    require(delta["bases"] == {BASE_RECEIPT: {}} and installed(delta, "old") == base.files,
            "升级包的 r21 基线错误")
    require(delta["new"].keys() == delta["old"].keys()
            and delta["new"].keys().isdisjoint(delta["unchanged"]), "差异清单冲突")
    planned = installed(delta, "new")
    changed = {p for p in base.files.keys() | planned.keys() if base.files.get(p) != planned.get(p)}
    require(delta["new"].keys() == changed, "差异清单与实际变更不符")
    require(all(p.startswith(("site/", "backend/ops/")) or p in
                {"backend/config/gunicorn_public.py", "backend/config/urls.py"} for p in changed),
            "检测到升级范围以外的变更")
    require(all(p.startswith("site/assets/") for p in changed - planned.keys()), "只能移除旧版站点资源")
    require(len(planned) == 223 and base.avatar not in changed, "r22 受管文件或继承资源不匹配")
    payload = {p[6:]: sha(data) for p, data in files.items() if p.startswith("delta/")}
    require(payload == {p: planned[p] for p in changed & planned.keys()}, "差异文件内容不匹配")
    require(b'VERSION = "ops-meetings r22"' in files["delta/backend/ops/system_status.py"], "后端版本错误")
    require(any("r22 · 待办、工单与例会".encode() in data for p, data in files.items() if p.endswith(".js")),
            "前端版本错误")
    schema = json.loads(files["schema.json"])
    require(len(schema["tables"]) == 44 and len(schema["history"]) == 41
            and schema["history"][-3:] == [["ops", m] for m in MIGRATIONS]
            and {k for k, h in schema["tables"].items() if h != base.schema["tables"][k]} == TARGET.keys(),
            "结构或迁移计划错误")
    require(all(f"backend/ops/migrations/{m}.py" in payload for m in MIGRATIONS), "迁移文件缺失")
    up, down = (files[base.sql_name(reverse)] for reverse in (False, True))
    require(up.count(b"ADD COLUMN") == down.count(b"DROP COLUMN") == 6
            and b"DROP COLUMN" not in up and b"R22_STOP_KEEP_R22_DATA" in down
            and not any(word in up + down for word in (b"DROP TABLE", b"DELETE FROM")), "SQL 保护检查失败")
    for name, data in files.items():
        scan(name, data)


def verify(data, base):
    require(data[:10] == bytes.fromhex("1f8b08000000000002ff"), "gzip 头不符合发布规范")
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(data, MAX_SIZE + 1)
    require(len(raw) <= MAX_SIZE and stream.eof and not stream.unused_data, "压缩数据异常、超限或有尾随数据")
    files = members(raw)
    check_payload(files, base)
    require(sha(raw) == TAR_SHA, "内容与已交付 r22 有差异，请检查源码、模板和前端依赖版本")
    print("r22 校验通过，95 个包内文件，223 个受管文件，44 张表，迁移至 0026。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="独立校验 r22 增量包")
    parser.add_argument("--base", type=Path, required=True, help="r21 原始 tar.gz")
    parser.add_argument("--archive", type=Path, required=True, help="待校验的 r22 tar.gz")
    args = parser.parse_args()
    try:
        base = read_base(args.base)
        require(args.archive.is_file() and args.archive.stat().st_size <= MAX_SIZE, "文件不存在或过大")
        data = args.archive.read_bytes()
        verify(data, base)
        print(f"{sha(data)}  {args.archive}")
    except (UnicodeError, KeyError, TypeError, AttributeError, tarfile.TarError, zlib.error):
        parser.exit(1, "校验失败，归档内容或格式异常。\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"校验失败，{exc}\n")
