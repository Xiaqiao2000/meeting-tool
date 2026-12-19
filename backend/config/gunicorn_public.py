"""Loopback origin for the same-host Nginx or Cloudflare Tunnel."""

from config.loopback import LOOPBACK_V4
import os

bind = LOOPBACK_V4 + ":" + str(int(os.environ.get("OPS_PUBLIC_PORT", "8796")))
workers = int(os.environ.get("OPS_WORKERS", "2"))
worker_class = "gthread"
logger_class = "config.gunicorn_log.ProjectLogger"
threads = int(os.environ.get("OPS_THREADS", "6"))
timeout = int(os.environ.get("OPS_WORKER_TIMEOUT", "120"))
graceful_timeout = 30
forwarded_allow_ips = LOOPBACK_V4
secure_scheme_headers = {"X-FORWARDED-PROTO": "https"}
forwarder_headers = ""
