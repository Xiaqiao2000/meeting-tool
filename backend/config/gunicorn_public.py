"""Loopback origin for the same-host Nginx or Cloudflare Tunnel."""

from config.loopback import LOOPBACK_V4
import os

bind = LOOPBACK_V4 + ":" + str(int(os.environ.get("OPS_PUBLIC_PORT", "8796")))
workers = 1
worker_class = "gthread"
logger_class = "config.gunicorn_log.ProjectLogger"
threads = 6
forwarded_allow_ips = LOOPBACK_V4
secure_scheme_headers = {"X-FORWARDED-PROTO": "https"}
forwarder_headers = ""
