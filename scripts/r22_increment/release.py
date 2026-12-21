"""Trusted r21 inputs and r22 release templates. No database or site access."""
from dataclasses import dataclass
import hashlib
import io
from ipaddress import IPv4Address, IPv6Address
import json
from pathlib import Path
import re
from socket import INADDR_LOOPBACK
import tarfile

from schema_plan import dba_sql, schema_plan

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RELEASE = "ops-meetings-r22"
BASE_SHA = "bf69eb11f338b2ebfc77d3b3c25f9162ee0a716a7fa06877dc6e875f889d40eb"
BASE_RECEIPT = "388c905abaa404386d5ab843c083084abdeca3e31e3b87c93524fe758b0caf07"
BASE_FILES = "1e8b8c893a08bc099e5e829405c45fda7c96d290757516d84f487061d1bece03"
LOOPBACK_V4 = str(IPv4Address(INADDR_LOOPBACK))
LOOPBACK_V6 = str(IPv6Address(1))
TEMPLATES = ("upgrade.sh", "upgrade.py", "database.py", "现场说明.md", "DBA执行步骤.md")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False).encode()


def checksums(files):
    return "".join(f"{sha(data)}  {path}\n" for path, data in sorted(files.items())
                   if path != "SHA256SUMS").encode()


def installed(delta, side):
    return {p: h for p, h in (delta["unchanged"] | delta[side]).items() if h}


@dataclass(frozen=True)
class Baseline:
    files: dict
    schema: dict
    shape: bytes
    database: str
    legacy_dir: str
    avatar: str

    def sql_name(self, down):
        return f"{self.database}_r22_{'回滚' if down else '升级'}.sql"


def read_base(path):
    # Pin the exact bytes before parsing. Never extract or execute the previous installer.
    require(path.is_file() and not path.is_symlink(), "需要原始 r21 增量包文件")
    require(path.stat().st_size == 774779, "r21 原包大小不匹配")
    data = path.read_bytes()
    require(sha(data) == BASE_SHA, "r21 原包 SHA-256 不匹配")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        def read(name):
            return tar.extractfile("ops-meetings-r21/" + name).read()

        require(sha(read("SHA256SUMS")) == BASE_RECEIPT, "r21 收据不匹配")
        files = installed(json.loads(read("delta.json")), "new")
        require(len(files) == 219 and sha(json.dumps(files, sort_keys=True).encode()) == BASE_FILES,
                "r21 受管文件清单不匹配")
        schema = json.loads(read("schema.json"))
        require(len(schema["tables"]) == 44 and len(schema["history"]) == 38, "r21 结构不匹配")
        # These identifiers are fixed by the trusted installer, never by local environment variables.
        db, = re.findall(r'cfg\.get\("OPS_DB_NAME"\) == "([a-z][a-z0-9_]*)"', read("upgrade.py").decode())
        legacy, = re.findall(r'for candidate in "\$parent/([a-z0-9-]+)"', read("一键升级.sh").decode())
        avatar, = (p for p in files if re.fullmatch(r"site/assets/team-avatars-[\w-]+\.jpg", p))
        return Baseline(files, schema, read("shape.sql"), db, legacy, avatar)


def support_files(base):
    files = {"shape.sql": base.shape, "schema.json": encoded(schema_plan(base.schema, base.database))}
    for down in (False, True):
        files[base.sql_name(down)] = dba_sql(base.schema, base.shape.decode(), base.database, down)
    for name in TEMPLATES:
        template = HERE / "templates" / (name + ".in")
        require(template.is_file() and not template.is_symlink(), f"模板文件异常 {name}")
        data = template.read_bytes().replace(b"__OMT_DATABASE__", base.database.encode())
        data = data.replace(b"__OMT_LEGACY_DIR__", base.legacy_dir.encode())
        require(b"__OMT_" not in data, f"模板存在未处理的标记 {name}")
        files["一键升级.sh" if name == "upgrade.sh" else name] = data
    return files
