import sys
import time
from threading import Lock
from uuid import uuid4

from django.core.signals import got_request_exception
from django.dispatch import receiver
from django.http import JsonResponse

from .runtime_log import event, exception_fields, request_id


@receiver(got_request_exception)
def capture_exception(sender, request, **kwargs):
    exc = sys.exception()
    if exc is not None:
        request.ops_failure = exception_fields(exc)


class RequestLog:
    def __init__(self, get_response):
        self.get_response = get_response
        self.failures = {}
        self.lock = Lock()
        self.next_cleanup = float("inf")

    def expired(self, now):
        if now < self.next_cleanup:
            return
        for key, (until, ref, repeats) in list(self.failures.items()):
            if until <= now:
                if repeats:
                    event(
                        "web",
                        "http.repeated",
                        "WARNING",
                        request_id=ref,
                        repeats=repeats,
                    )
                del self.failures[key]
        self.next_cleanup = min(
            (group[0] for group in self.failures.values()), default=float("inf")
        )

    def __call__(self, request):
        ref = uuid4().hex
        token = request_id.set(ref)
        started = time.monotonic()
        try:
            response = self.get_response(request)
            now = time.monotonic()
            elapsed = round((now - started) * 1000)
            is_api = request.path_info.startswith("/api/")
            route = getattr(request.resolver_match, "route", None) or "(unmatched)"
            method = (
                request.method
                if request.method
                in {"GET", "POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS"}
                else "OTHER"
            )
            with self.lock:
                self.expired(now)
                if response.status_code >= 500 or (is_api and elapsed >= 2000):
                    failure = response.status_code >= 500
                    details = getattr(request, "ops_failure", {})
                    key = (
                        method,
                        route,
                        response.status_code,
                        details.get("error_type"),
                        tuple(details.get("stack", ())[-2:]),
                    )
                    group = self.failures.get(key)
                    if group and group[0] > now:
                        until, ref, repeats = group
                        self.failures[key] = until, ref, repeats + 1
                    else:
                        # Cardinality is bounded by known methods, URL patterns and stack locations.
                        self.failures[key] = now + 300, ref, 0
                        self.next_cleanup = min(self.next_cleanup, now + 300)
                        event(
                            "web",
                            "http.error" if failure else "http.slow",
                            "ERROR" if failure else "WARNING",
                            request_id=ref,
                            method=method,
                            route=route,
                            status=response.status_code,
                            duration_ms=elapsed,
                            **details,
                        )
            if is_api:
                if response.status_code >= 500:
                    # Preserve the status and existing response headers.
                    message = "域认证服务暂不可用" if getattr(request, "ops_auth_unavailable", False) else "服务暂时异常"
                    safe = JsonResponse(
                        {"error": f"{message}，排查编号 {ref}", "reference": ref}
                    )
                    response.content = safe.content
                    response["Content-Type"] = safe["Content-Type"]
                    response["Content-Length"] = str(len(safe.content))
                response["X-Request-ID"] = request_id.get()
            return response
        finally:
            request_id.reset(token)
