"""Dedicated loopback-only administration origin for an enrolled emergency account."""
from config.loopback import LOOPBACK_V4, LOOPBACK_V6
from .public_settings import *  # noqa: F403

ALLOWED_HOSTS = [LOOPBACK_V4, "localhost", f"[{LOOPBACK_V6}]"]
CSRF_TRUSTED_ORIGINS = []
AUTHENTICATION_BACKENDS = ["ops.authentication.EmergencyBackend"]
OPS_AUTH_MODE = "local"
OPS_PUBLIC_EXISTING_ACCOUNTS = False
OPS_CLOUDFLARE_ORIGIN = False
OPS_BASE_PATH = FORCE_SCRIPT_NAME = ""
STATIC_URL = "/assets/"
SESSION_COOKIE_NAME = "ops_management_session"
CSRF_COOKIE_NAME = "csrftoken"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = "/"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
MIDDLEWARE = ["ops.authentication.loopback_only", *MIDDLEWARE]
