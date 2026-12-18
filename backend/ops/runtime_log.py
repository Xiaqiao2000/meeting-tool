"""One append-only JSON-lines file per service and Shanghai calendar day."""

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt
import json
import os
import re
import sys
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
LOCAL_TIME = ZoneInfo("Asia/Shanghai")
RETENTION_DAYS = 14
ARCHIVE_BYTES = 256 * 1024 * 1024
request_id = ContextVar("request_id", default="")
_last_cleanup = {}
_unavailable = set()
_lock = Lock()


def prune(service, today):
    cutoff = today - timedelta(days=RETENTION_DAYS - 1)
    used = 0
    for path in sorted(LOG_DIR.glob(f"{service}-????-??-??.log"), reverse=True):
        try:
            day = date.fromisoformat(path.stem.removeprefix(service + "-"))
            if day >= today:
                continue
            size = path.stat().st_size
            if day < cutoff or used + size > ARCHIVE_BYTES:
                path.unlink()
            else:
                used += size
        except (FileNotFoundError, ValueError):
            continue


def event(service, name, level="INFO", **fields):
    now = datetime.now(LOCAL_TIME)
    entry = dict(
        time=now.isoformat(timespec="milliseconds"),
        level=level,
        service=service,
        event=name,
        pid=os.getpid(),
        **fields,
    )
    line = (
        json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode()
    try:
        with _lock:
            LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = LOG_DIR / f"{service}-{now.date()}.log"
            # Each event opens its dated file. Pre-fork workers never share a
            # rotating descriptor, and simultaneous writers append whole lines.
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
            fd = os.open(path, flags, 0o600)
            locked = False
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                else:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    locked = True
                start = os.lseek(fd, 0, os.SEEK_END)
                if os.write(fd, line) != len(line):
                    # Leave the previous complete JSON records readable on a full disk.
                    os.ftruncate(fd, start)
                    raise OSError("Incomplete runtime log write")
            finally:
                if locked:
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                os.close(fd)
            if _last_cleanup.get(service) != now.date():
                prune(service, now.date())
                _last_cleanup[service] = now.date()
            _unavailable.discard(service)
    except OSError:
        with _lock:
            if service not in _unavailable:
                _unavailable.add(service)
                print(
                    f"OPS {service} runtime log unavailable; check logs directory",
                    file=sys.stderr,
                )


def exception_fields(exc):
    frames = []
    tb = exc.__traceback__
    while tb:
        code = tb.tb_frame.f_code
        frames.append(f"{Path(code.co_filename).name}:{tb.tb_lineno}:{code.co_name}")
        tb = tb.tb_next
    return {"error_type": type(exc).__name__, "stack": frames[-16:]}


def safe_issue_key(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*-[0-9]+", value)
        else None
    )
