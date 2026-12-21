"""Reproduce the delivered r22.1 frontend overlay from a clean checkout."""
import argparse
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from verify import (
    BASE_ID, PATCHABLE, RELEASE, ROOT, checksums, read_base,
    require, sha, support_files, verify,
)


def frontend_files(base):
    frontend = ROOT / "frontend"
    require((frontend / "node_modules/vite").is_dir(), "请先在 frontend 目录执行 npm ci")
    with tempfile.TemporaryDirectory(prefix="r22.1-site-") as temp:
        out = Path(temp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
        subprocess.run(["npm", "run", "typecheck"], cwd=frontend, env=env, check=True)
        # Reuse the release-only Vue style hash and inherited avatar handling.
        subprocess.run(["node", "scripts/r22-site.mjs", str(out), base.avatar.removeprefix("site/")],
                       cwd=frontend, env=env, check=True)
        files = {}
        for path in out.rglob("*"):
            require(not path.is_symlink(), "构建目录含符号链接")
            if path.is_file():
                name = "site/" + path.relative_to(out).as_posix()
                require(PATCHABLE.fullmatch(name) or name == "site/assets/usage.md", "构建产物超出范围")
                files[name] = path.read_bytes()
        return files


def manifest(base, new):
    old = base.files
    require(all(p.startswith("site/") for p in new), "只允许前端文件")
    require(new.get(base.avatar) == old[base.avatar], "不得替换继承的头像资源")
    changed = {p for p in old.keys() | new.keys() if p.startswith("site/") and old.get(p) != new.get(p)}
    require(all(PATCHABLE.fullmatch(p) for p in changed), "仅允许变更入口、JS 和 CSS 资源")
    # The r22.1 receipt covers the original ASCII-escaped manifest bytes.
    return json.dumps({
        "bases": {BASE_ID: {}},
        "old": {p: old.get(p) for p in changed},
        "new": {p: new.get(p) for p in changed},
        "unchanged": {p: h for p, h in old.items() if p not in changed},
    }, indent=2, sort_keys=True, ensure_ascii=True).encode()


def payload(base, content):
    new = {p: sha(v) for p, v in content.items()}
    require(base.avatar not in new, "不得打包继承的头像资源")
    new[base.avatar] = base.files[base.avatar]
    files = support_files(base)
    files["delta.json"] = manifest(base, new)
    files.update({"delta/" + p: data for p, data in content.items() if base.files.get(p) != new[p]})
    files["SHA256SUMS"] = checksums(files)
    return files


def pack(files):
    stream = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=stream, mode="wb", compresslevel=9, mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.GNU_FORMAT) as tar:
            for name, data in sorted(files.items()):
                item = tarfile.TarInfo(RELEASE + "/" + name)
                item.mode = 0o755 if name == "一键升级.sh" else 0o644
                item.size = len(data)
                tar.addfile(item, io.BytesIO(data))
    return stream.getvalue()


def build(base_path, out):
    target = out / (RELEASE + ".tar.gz")
    require(not target.exists() and not target.is_symlink(), "目标包已存在，请指定新输出目录")
    base = read_base(base_path)
    package = pack(payload(base, frontend_files(base)))
    verify(package, base)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out, prefix=".building-") as tmp:
        tmp.write(package)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, target)
    print(f"{sha(package)}  {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从原始 r22 增量包构建 r22.1 前端补丁")
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args.base, args.out)
    except (ValueError, OSError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"构建失败，{exc}\n")
