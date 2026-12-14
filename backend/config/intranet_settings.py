"""Shared staff and enrolled local administrator login on the field deployment."""

from django.core.exceptions import ImproperlyConfigured

from . import public_settings
from .public_settings import *

if (
    public_settings.OPS_AUTH_MODE != "ad"
    or public_settings.OPS_PUBLIC_EXISTING_ACCOUNTS
):
    raise ImproperlyConfigured("内网统一入口要求启用域账号认证")
OPS_AUTH_MODE = "mixed"
AUTHENTICATION_BACKENDS = [
    "ops.authentication.DomainBackend",
    "ops.authentication.IntranetAdminBackend",
]
