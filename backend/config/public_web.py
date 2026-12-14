import re

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_safe
from whitenoise.middleware import WhiteNoiseMiddleware


# Vite emits flat, fingerprinted filenames under assets/. Do not expose maps,
# dotfiles, sources or files accidentally copied into this directory.
ASSET_PATH = re.compile(
    r"/assets/[A-Za-z0-9_][A-Za-z0-9_.-]*-[A-Za-z0-9_-]{8}"
    r"\.(?:css|js|woff2?|png|jpe?g|svg|webp|avif|ico)"
)


class BuildAssetsMiddleware(WhiteNoiseMiddleware):
    def __call__(self, request):
        if ASSET_PATH.fullmatch(request.path_info):
            return super().__call__(request)
        return self.get_response(request)


def private_cache_policy(get_response):
    def middleware(request):
        response = get_response(request)
        if (
            not ASSET_PATH.fullmatch(request.path_info)
            or response.status_code not in (200, 206, 304)
        ):
            add_never_cache_headers(response)
            response["CDN-Cache-Control"] = "no-store"
        return response

    return middleware


@require_safe
def frontend(request, pk=None):
    index = (settings.FRONTEND_DIST / "index.html").read_bytes()
    before, head, after = index.partition(b"<head>")
    if not head:
        raise ImproperlyConfigured("前端 index.html 缺少 <head> 标签")
    base = f'<base href="{settings.OPS_BASE_PATH}/">'.encode("ascii")
    return HttpResponse(before + head + base + after, content_type="text/html; charset=utf-8")
