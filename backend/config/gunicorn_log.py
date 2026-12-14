import logging
from time import monotonic

from gunicorn.glogging import Logger
from ops.runtime_log import event, exception_fields


class ServiceHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.last_warning = {}

    def emit(self, record):
        lifecycle = {
            "Starting gunicorn %s": "web.start",
            "Booting worker with pid: %s": "web.worker_start",
            "Worker exiting (pid: %s)": "web.worker_exit",
            "Shutting down: %s": "web.stop",
            "Hang up: %s": "web.reload",
        }
        name = lifecycle.get(record.msg) if isinstance(record.msg, str) else None
        if not name and record.levelno < logging.WARNING:
            return
        source = f"{record.module}:{record.lineno}"
        if not name:
            # Gunicorn can pass raw client input in formatting arguments.
            # Keep only the originating code location and safe traceback.
            now = monotonic()
            if now < self.last_warning.get(source, 0):
                return
            self.last_warning[source] = now + 300
        details = (
            exception_fields(record.exc_info[1])
            if record.exc_info and record.exc_info[1]
            else {}
        )
        event(
            "web", name or "gunicorn.error", record.levelname, source=source, **details
        )


class ProjectLogger(Logger):
    def setup(self, cfg):
        super().setup(cfg)
        self.error_log.handlers[:] = [ServiceHandler()]
