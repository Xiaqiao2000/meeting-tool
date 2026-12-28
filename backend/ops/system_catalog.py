"""Read the production system directory for Jira's project-key picker."""

import hashlib
import json
import os
import re
from http.client import HTTPException, InvalidURL
from itertools import count
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from django.core.cache import cache

from .http import Problem, endpoint
from .jira_client import NoRedirect
from .jira_create_api import PROJECT_KEY_PATTERN
from .runtime_log import event

_PAGE_SIZE = 500
_TIMEOUT = 8
_directory_lock = Lock()
_last_warning = {}


class _CatalogError(ValueError):
    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.reason = reason
        self.code = code if isinstance(code, str) and re.fullmatch(r"[0-9]{1,6}", code) else None


def _log_failure(exc, started):
    fields = {}
    if isinstance(exc, _CatalogError):
        reason = exc.reason
        if exc.code is not None:
            fields["business_code"] = exc.code
    elif isinstance(exc, HTTPError):
        exc.close()
        reason = "http"
        if type(exc.code) is int and 100 <= exc.code <= 599:
            fields["http_status"] = exc.code
    elif isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
        reason = "timeout"
    elif isinstance(exc, (ValueError, InvalidURL)):
        reason = "configuration"
    else:
        reason = "transport"
    # The directory lock serializes this block. Keep only fixed categories as
    # keys so changing upstream values cannot evade throttling or grow state.
    last = _last_warning.get(reason)
    if last is None or started - last >= 60:
        _last_warning[reason] = started
        event("web", "cmdb.systems_failed", "WARNING", reason=reason, **fields)


@endpoint("GET")
def jira_systems(request, data):
    url = os.environ.get("OPS_CMDB_SYSTEM_URL", "").strip()
    if not url:
        return {"configured": False, "systems": []}
    key = "jira-systems-" + hashlib.sha256(url.encode()).hexdigest()
    systems = cache.get(key)
    if systems is None:
        systems = load_directory(key, url)
    return {"configured": True, "systems": systems}


def _directory_pages(url, deadline):
    target = urlsplit(url)
    if (target.scheme not in ("http", "https") or not target.hostname or target.username is not None
            or target.password is not None or target.fragment or target.port == 0):
        raise ValueError
    opener = build_opener(ProxyHandler({}), NoRedirect())
    # Keep the original lookup budgets across all pages, not per request.
    remaining = 2 * 1024 * 1024
    previous = None
    for page in count(1):
        query = {
            "configData": "system_list", "page": page, "pageSize": _PAGE_SIZE,
            "filter": "system_production_status = 投产", "fields": ["systemId", "systemName"],
        }
        req = Request(url, data=json.dumps(query).encode(), headers={"Content-Type": "application/json"})
        timeout = deadline - monotonic()
        if timeout <= 0:
            raise TimeoutError
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            raise _CatalogError("response_size")
        if monotonic() > deadline:
            raise TimeoutError
        try:
            result = json.loads(raw)
        except (ValueError, RecursionError):
            raise _CatalogError("invalid_json") from None
        if not isinstance(result, dict):
            raise _CatalogError("response_schema")
        if "retCode" in result or "retData" in result:
            raise _CatalogError("mixed_envelope" if "code" in result or "data" in result else "legacy_envelope")
        code = result.get("code")
        if not isinstance(code, str):
            raise _CatalogError("invalid_code")
        if code != "0000":
            raise _CatalogError("business_error", code)
        rows = result.get("data")
        if not isinstance(rows, list):
            raise _CatalogError("invalid_data")
        if rows == previous:
            # A gateway ignoring the page parameter would loop indefinitely.
            raise _CatalogError("repeated_page")
        yield rows
        if len(rows) < _PAGE_SIZE:
            return
        previous = rows


def _merge_page(names, rows):
    valid = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        code, name = row.get("systemId"), row.get("systemName")
        if not isinstance(code, str) or not isinstance(name, str):
            continue
        code = code.strip().upper()
        if PROJECT_KEY_PATTERN.fullmatch(code) and name.strip():
            names.setdefault(code, name.strip())
            valid = True
    if rows and not valid:
        raise _CatalogError("invalid_rows")


def load_directory(key, url):
    # One directory per process. Concurrent misses share the same lookup, including failures.
    if not _directory_lock.acquire(blocking=False):
        if _directory_lock.acquire(timeout=_TIMEOUT):
            _directory_lock.release()
            systems = cache.get(key)
            if systems is not None:
                return systems
        raise Problem("读取 CMDB 投产系统清单失败", 502)
    try:
        systems = cache.get(key)
        if systems is not None:
            return systems
        started = monotonic()
        try:
            names = {}
            for rows in _directory_pages(url, started + _TIMEOUT):
                _merge_page(names, rows)
            systems = [{"systemId": code, "systemName": names[code]} for code in sorted(names)]
        except (ValueError, OSError, HTTPException) as exc:
            _log_failure(exc, started)
            raise Problem("读取 CMDB 投产系统清单失败", 502) from None
        cache.set(key, systems, 300)
        return systems
    finally:
        _directory_lock.release()
