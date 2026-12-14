"""Site-restricted administration through the on-host HTTP reverse proxy."""
import os

from django.core.exceptions import ImproperlyConfigured

from .admin_networks import parse_admin_networks
from .public_settings import *  # noqa: F403
from .site_origin import intranet_site_address


try:
    PUBLIC_ORIGIN, business_path = intranet_site_address(os.environ)
    OPS_ADMIN_NETWORKS = parse_admin_networks(os.environ.get("OPS_ADMIN_NETWORKS", ""))
except ValueError as error:
    raise ImproperlyConfigured(str(error)) from error

OPS_BASE_PATH = FORCE_SCRIPT_NAME = "/meeting-tool-admin"
if business_path == OPS_BASE_PATH or business_path.startswith(OPS_BASE_PATH + "/"):
    raise ImproperlyConfigured("OPS_BASE_PATH 与独立管理入口路径冲突")
AUTHENTICATION_BACKENDS = ["ops.authentication.OfficeAdminBackend"]
OPS_AUTH_MODE = "local"
OPS_PUBLIC_EXISTING_ACCOUNTS = False
OPS_CLOUDFLARE_ORIGIN = False
CSRF_TRUSTED_ORIGINS = [PUBLIC_ORIGIN]
STATIC_URL = OPS_BASE_PATH + "/assets/"
SESSION_COOKIE_NAME = "omt_office_admin_session"
CSRF_COOKIE_NAME = "omt_csrftoken"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = OPS_BASE_PATH + "/"
MIDDLEWARE = ["ops.authentication.office_admin_only", *MIDDLEWARE]
