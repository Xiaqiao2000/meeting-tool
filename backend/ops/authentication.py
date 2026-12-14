from config.loopback import LOOPBACK_V4, LOOPBACK_V6
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.hashers import make_password
from django.http import HttpResponseForbidden

from . import directory
from .http import Problem
from .models import Person


class DomainBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password or username.casefold() == "admin":
            return None
        try:
            account = directory.authenticate(username, password)
        except directory.InvalidDomainAccount:
            return None
        except Exception as exc:
            if request is not None:
                request.ops_auth_unavailable = True
                request.ops_failure = {"error_type": type(exc).__name__}
            raise Problem("域认证服务暂不可用，请稍后重试", 503) from None
        # The database has a unique username; imports and first logins share the same row.
        person, _ = Person.objects.get_or_create(
            username__iexact=account,
            defaults={"username": account, "role": "pending", "password": lambda: make_password(None)},
        )
        if person.username.casefold() != account.casefold() or not person.is_active:
            raise Problem("账号不可用，请联系管理员", 403)
        return person


EMERGENCY_GROUP = "ops-local-emergency"


def enrolled_admin(user):
    return (user is not None and user.username == "admin" and user.role == "admin"
            and user.groups.filter(name=EMERGENCY_GROUP).exists())


class IntranetAdminBackend(ModelBackend):
    """Authenticate the enrolled local admin on the explicitly configured intranet site."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or username.casefold() != "admin" or request is None:
            return None
        user = super().authenticate(request, username="admin", password=password)
        return user if enrolled_admin(user) else None

    def get_user(self, user_id):
        user = super().get_user(user_id)
        return user if enrolled_admin(user) else None


class EmergencyBackend(IntranetAdminBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if request is None or not self.request_allowed(request):
            return None
        return super().authenticate(request, username, password, **kwargs)

    def request_allowed(self, request):
        return local_management_request(request)


def local_management_request(request):
    try:
        loopback = ip_address(request.META.get("REMOTE_ADDR", "")).is_loopback
    except ValueError:
        return False
    host = urlsplit("//" + request.get_host()).hostname
    return loopback and host in {LOOPBACK_V4, LOOPBACK_V6, "localhost"} and not any(
        key.startswith(("HTTP_X_FORWARDED", "HTTP_CF_")) or key in ("HTTP_FORWARDED", "HTTP_X_REAL_IP")
        for key in request.META
    )


def loopback_only(get_response):
    def handle(request):
        if not local_management_request(request):
            return HttpResponseForbidden()
        return get_response(request)
    return handle


class OfficeAdminBackend(EmergencyBackend):
    """Restore only enrolled admin sessions created on this management listener."""

    def request_allowed(self, request):
        return getattr(request, "ops_admin_client_ip", None) is not None


def office_management_client(request):
    if request.scheme != "http":
        return None
    authority = urlsplit(settings.PUBLIC_ORIGIN)
    host = request.META.get("HTTP_HOST", "").lower()
    if host != authority.netloc and not (authority.port is None and host == authority.netloc + ":80"):
        return None
    origin = request.META.get("HTTP_ORIGIN")
    if origin is not None or request.method not in ("GET", "HEAD", "OPTIONS"):
        if origin != settings.PUBLIC_ORIGIN:
            return None
    remote = request.META.get("REMOTE_ADDR", "")
    claimed = request.META.get("HTTP_X_OMT_ADMIN_CLIENT", "")
    if "%" in remote or "%" in claimed:
        return None
    try:
        if not ip_address(remote).is_loopback:
            return None
        client = ip_address(claimed)
    except ValueError:
        return None
    return client if any(client in net for net in settings.OPS_ADMIN_NETWORKS) else None


def office_admin_only(get_response):
    def handle(request):
        client = office_management_client(request)
        if client is None:
            return HttpResponseForbidden("管理入口访问条件不符", headers={"Cache-Control": "no-store"})
        request.ops_admin_client_ip = str(client)
        return get_response(request)
    return handle
