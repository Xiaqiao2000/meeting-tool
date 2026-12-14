from config.loopback import LOOPBACK_V4, LOOPBACK_V6
from hashlib import sha256
from time import time

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse


class LoginLimit:
    """Count denied passwords by domain account and trusted client address."""

    def __init__(self, request, username):
        window, elapsed = divmod(int(time()), 300)
        self.retry_after = 300 - elapsed
        address = getattr(request, "ops_admin_client_ip", None) or request.META.get("REMOTE_ADDR", "")
        if getattr(settings, "OPS_CLOUDFLARE_ORIGIN", False) and address in (LOOPBACK_V4, LOOPBACK_V6):
            address = request.META.get("HTTP_CF_CONNECTING_IP") or address
        identities = {"account": username.casefold(), "ip": address}
        self.keys = [
            f"login:{kind}:{sha256(value.encode()).hexdigest()}:{window}"
            for kind, value in identities.items()
        ]

    def response_if_limited(self):
        if any(cache.get(key, 0) >= 8 for key in self.keys):
            return JsonResponse({"error": "登录失败次数过多，请稍后再试"}, status=429,
                                headers={"Retry-After": str(self.retry_after)})
        return None

    def denied(self):
        for key in self.keys:
            if not cache.add(key, 1, timeout=600):
                try:
                    cache.incr(key)
                except ValueError:
                    cache.add(key, 1, timeout=600)
