"""Private, per-database settings shared by the web and worker on this host."""
import hashlib
import os
from pathlib import Path
import tempfile

from django.conf import settings

from .http import Problem


def site_signing_key():
    # The macOS worker has its own Django session secret. For site-owned
    # settings and private drafts use the same file as the retention verifier.
    source = os.environ.get("OPS_AUDIT_RETENTION_KEY_FILE")
    if not source:
        return settings.SECRET_KEY
    key = Path(source).read_text().strip()
    if not key:
        raise ValueError("站点签名文件为空")
    return key


def private_path(folder, suffix, override):
    root = Path(__file__).resolve().parents[2]
    default = root / (".local" if (root / "frontend").is_dir() else "shared") / folder
    directory = Path(getattr(settings, override, default))
    name = settings.DATABASES["default"]["NAME"]
    return directory / (hashlib.sha256(name.encode()).hexdigest()[:24] + suffix)


def write_private(path, content, error):
    tmp = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink() or path.is_symlink():
            raise Problem(error, 503)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
    except OSError as exc:
        raise Problem(error, 503) from exc
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
