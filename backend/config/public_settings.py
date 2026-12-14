"""Business deployment of the API and a prebuilt Vue application."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .mount_path import normalize_base_path
from .site_origin import parse_site_origin
from .settings import *  # noqa: F403
from .settings import MIDDLEWARE as BASE_MIDDLEWARE


try:
    PUBLIC_HOST, PUBLIC_ORIGIN = parse_site_origin(
        os.environ["OPS_PUBLIC_ORIGIN"],
        schemes=("https", "http") if os.getenv("OPS_ALLOW_INTRANET_HTTP") == "true" else ("https",),
    )
    OPS_BASE_PATH = normalize_base_path(os.getenv("OPS_BASE_PATH", ""))
except ValueError as error:
    raise ImproperlyConfigured(str(error)) from error
PUBLIC_HTTPS = PUBLIC_ORIGIN.startswith("https://")
# Nginx removes the prefix from PATH_INFO. Django uses SCRIPT_NAME when it
# generates an external URL, including HTTPS redirects.
FORCE_SCRIPT_NAME = OPS_BASE_PATH
ALLOWED_HOSTS = [PUBLIC_HOST]
CSRF_TRUSTED_ORIGINS = [PUBLIC_ORIGIN]
ROOT_URLCONF = "config.public_urls"
WSGI_APPLICATION = "config.wsgi.application"
APPEND_SLASH = False

# Gunicorn accepts X-Forwarded-Proto only from the same-host proxy.
SECURE_SSL_REDIRECT = PUBLIC_HTTPS
SECURE_HSTS_SECONDS = 31536000 if PUBLIC_HTTPS and not OPS_BASE_PATH else 0
SESSION_COOKIE_NAME = "omt_sessionid" if OPS_BASE_PATH else "sessionid"
CSRF_COOKIE_NAME = "omt_csrftoken" if OPS_BASE_PATH else "csrftoken"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = OPS_BASE_PATH + "/"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = PUBLIC_HTTPS
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
# The Vue API client reads this token and sends it in X-CSRFToken.
CSRF_COOKIE_HTTPONLY = False

FRONTEND_DIST = Path(os.environ["OPS_FRONTEND_DIST"]).resolve()
if not (FRONTEND_DIST / "index.html").is_file() or not (FRONTEND_DIST / "assets").is_dir():
    raise ImproperlyConfigured("OPS_FRONTEND_DIST must contain index.html and assets/")
STATIC_ROOT = FRONTEND_DIST / "assets"
STATIC_URL = OPS_BASE_PATH + "/assets/"
WHITENOISE_USE_FINDERS = WHITENOISE_AUTOREFRESH = False
# BuildAssetsMiddleware permits only fingerprinted assets at this prefix.
WHITENOISE_IMMUTABLE_FILE_TEST = r"^/assets/"

MIDDLEWARE = [
    BASE_MIDDLEWARE[0],  # Runtime log covers failures in the middleware below.
    "config.public_web.private_cache_policy",
    "django.middleware.common.CommonMiddleware",  # Validates Host for every request.
    BASE_MIDDLEWARE[1],  # SecurityMiddleware also protects static files.
    "config.public_web.BuildAssetsMiddleware",
    *BASE_MIDDLEWARE[2:],
]

OPS_CLOUDFLARE_ORIGIN = True
OPS_PUBLIC_EXISTING_ACCOUNTS = os.getenv("OPS_PUBLIC_EXISTING_ACCOUNTS") == "true"
if OPS_PUBLIC_EXISTING_ACCOUNTS:
    # Keep the backend path used by existing sessions during the phased rollout.
    OPS_AUTH_MODE = "local"
    AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
elif OPS_AUTH_MODE != "ad":
    raise ImproperlyConfigured("业务入口要求启用域认证")
else:
    AUTHENTICATION_BACKENDS = ["ops.authentication.DomainBackend"]
