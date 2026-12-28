"""Read the production system directory for Jira's project-key picker."""

import hashlib
import json
import os
from http.client import HTTPException
from itertools import count
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from django.core.cache import cache

from .http import Problem, endpoint
from .jira_client import NoRedirect
from .jira_create_api import PROJECT_KEY_PATTERN

_PAGE_SIZE = 500
_TIMEOUT = 8
_directory_lock = Lock()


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


def _directory_pages(url):
    target = urlsplit(url)
    if (target.scheme not in ("http", "https") or not target.hostname or target.username is not None
            or target.password is not None or target.fragment or target.port == 0):
        raise ValueError
    opener = build_opener(ProxyHandler({}), NoRedirect())
    # Keep the original lookup budgets across all pages, not per request.
    deadline = monotonic() + _TIMEOUT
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
        if remaining < 0 or monotonic() > deadline:
            raise ValueError
        result = json.loads(raw)
        if page == 1 and isinstance(result, list):
            # Older gateways send the complete directory as a bare array.
            yield result
            return
        if not isinstance(result, dict) or result.get("code") != "0000":
            raise ValueError
        rows = result.get("data")
        if not isinstance(rows, list) or rows == previous:
            # A gateway ignoring the page parameter would loop indefinitely.
            raise ValueError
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
        raise ValueError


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
        try:
            names = {}
            for rows in _directory_pages(url):
                _merge_page(names, rows)
            systems = [{"systemId": code, "systemName": names[code]} for code in sorted(names)]
        except (ValueError, OSError, HTTPException) as exc:
            raise Problem("读取 CMDB 投产系统清单失败", 502) from exc
        cache.set(key, systems, 300)
        return systems
    finally:
        _directory_lock.release()
