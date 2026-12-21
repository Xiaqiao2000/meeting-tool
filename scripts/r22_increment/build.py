"""Build the r21 -> r22 overlay from this checkout and the original r21 tarball."""
import argparse
import gzip
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from release import (
    BASE_RECEIPT, LOOPBACK_V4, LOOPBACK_V6, RELEASE, ROOT, checksums,
    encoded, read_base, require, sha, support_files,
)
from schema_plan import MIGRATIONS
from verify import verify

# These publicly adapted files were unchanged on the r21 deployment. Keep the original
# receipts and bytes on the target instead of overwriting them with development variants.
INHERIT = {
    "backend/config/management_settings.py", "backend/config/office_admin_settings.py",
    "backend/config/public_settings.py", "backend/config/settings.py",
    "backend/ops/assistant_settings.py", "backend/ops/audit_retention.py",
    "backend/ops/authentication.py", "backend/ops/model_gateway.py",
    "backend/ops/public_login.py", "backend/ops/site_files.py", "backend/ops/workbench.py",
}
ADDED = {"backend/ops/incident_report.py", *(f"backend/ops/migrations/{m}.py" for m in MIGRATIONS)}


def backend_bytes(name):
    source = ROOT / name
    require(source.is_file() and source.resolve() == source, f"后端文件缺失或路径异常 {name}")
    data = source.read_bytes()
    # The r21 runtime has no config.loopback helper. Inline the same local-only
    # constants in the two changed modules without changing the application checkout.
    if name in {"backend/config/gunicorn_public.py", "backend/ops/jira_client.py"}:
        both = name.endswith("jira_client.py")
        line = b"from config.loopback import LOOPBACK_V4" + (b", LOOPBACK_V6" if both else b"") + b"\n"
        require(data.count(line) == 1, f"未识别的回环地址引用 {name}")
        data = data.replace(line, b"")
        data = data.replace(b'LOOPBACK_V4 + ":"', f'"{LOOPBACK_V4}:"'.encode())
        data = data.replace(b"LOOPBACK_V4", f'"{LOOPBACK_V4}"'.encode())
        data = data.replace(b"LOOPBACK_V6", f'"{LOOPBACK_V6}"'.encode())
    return data


def frontend_files(base):
    frontend = ROOT / "frontend"
    require((frontend / "node_modules/vite").is_dir(), "请先在 frontend 目录执行 npm ci")
    with tempfile.TemporaryDirectory(prefix="r22-site-") as temp:
        out = Path(temp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
        subprocess.run(["npm", "run", "typecheck"], cwd=frontend, env=env, check=True)
        subprocess.run(["node", "scripts/r22-site.mjs", str(out), base.avatar.removeprefix("site/")],
                       cwd=frontend, env=env, check=True)
        for path in out.rglob("*"):
            require(not path.is_symlink(), "构建产物不能包含符号链接")
            if path.is_file():
                rel = path.relative_to(out)
                require(rel.as_posix() in {"index.html", "assets/usage.md"}
                        or (rel.parent == Path("assets") and rel.suffix in {".css", ".js"}),
                        "前端输出包含未批准文件")
                yield "site/" + rel.as_posix(), path.read_bytes()


def payload(base, site):
    old = base.files
    require(INHERIT <= old.keys() and ADDED.isdisjoint(old), "r21 后端基线不匹配")
    new = {p: h for p, h in old.items() if p.startswith("bin/") or p in INHERIT or p == base.avatar}
    content = {p: backend_bytes(p) for p in old.keys() | ADDED if p.startswith("backend/") and p not in INHERIT}
    for name, data in site:
        require(name.startswith("site/") and name not in new and name not in content, "前端资源冲突")
        content[name] = data
    new.update({p: sha(data) for p, data in content.items()})
    changed = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    files = support_files(base)
    files["delta.json"] = encoded({
        "old": {p: old.get(p) for p in changed}, "new": {p: new.get(p) for p in changed},
        "unchanged": {p: h for p, h in old.items() if p not in changed}, "bases": {BASE_RECEIPT: {}},
    })
    files.update({"delta/" + p: content[p] for p in changed if p in new})
    files["SHA256SUMS"] = checksums(files)
    return files


def pack(files):
    raw = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=9, mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.GNU_FORMAT) as tar:
            for path, data in sorted(files.items()):
                item = tarfile.TarInfo(RELEASE + "/" + path)
                item.size = len(data)
                item.mode = 0o755 if path == "一键升级.sh" else 0o644
                tar.addfile(item, io.BytesIO(data))
    return raw.getvalue()


def build(base_path, out):
    target = out / (RELEASE + ".tar.gz")
    require(not target.exists() and not target.is_symlink(), "目标包已存在，请指定新输出目录")
    base = read_base(base_path)
    package = pack(payload(base, frontend_files(base)))
    verify(package, base)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish only verified bytes. A concurrent builder must not overwrite an existing release.
    with tempfile.NamedTemporaryFile(dir=out, prefix=".building-") as temp:
        temp.write(package)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, target)
    print(f"{sha(package)}  {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="复现 r21 到 r22 的增量升级包")
    parser.add_argument("--base", type=Path, required=True, help="r21 原始 tar.gz")
    parser.add_argument("--out", type=Path, required=True, help="输出目录")
    args = parser.parse_args()
    try:
        build(args.base, args.out)
    except (ValueError, OSError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"构建失败，{exc}\n")
