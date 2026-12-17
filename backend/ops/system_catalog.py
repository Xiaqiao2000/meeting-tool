"""Read the production system directory for Jira's project-key picker."""

import hashlib
import json
import os
from http.client import HTTPException
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from django.core.cache import cache

from .http import Problem, endpoint
from .jira_client import NoRedirect
from .jira_create_api import PROJECT_KEY_PATTERN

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


def load_directory(key, url):
    # One directory per process. Concurrent misses share the same lookup, including failures.
    if not _directory_lock.acquire(blocking=False):
        if _directory_lock.acquire(timeout=8):
            _directory_lock.release()
            systems = cache.get(key)
            if systems is not None:
                return systems
        raise Problem("读取 CMDB 投产系统清单失败", 502)
    try:
        systems = cache.get(key)
        if systems is not None:
            return systems
        query = {
            "configData": "system_list", "page": 1000,
            "filter": "system_production_status = 投产", "fields": ["systemId", "systemName"],
        }
        try:
            target = urlsplit(url)
            if (target.scheme not in ("http", "https") or not target.hostname or target.username is not None
                    or target.password is not None or target.fragment or target.port == 0):
                raise ValueError
            req = Request(url, data=json.dumps(query).encode(), headers={"Content-Type": "application/json"})
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError
            rows = json.loads(raw)
            if not isinstance(rows, list):
                raise ValueError
            names = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code, name = row.get("systemId"), row.get("systemName")
                if not isinstance(code, str) or not isinstance(name, str):
                    continue
                code = code.strip().upper()
                if PROJECT_KEY_PATTERN.fullmatch(code) and name.strip():
                    names.setdefault(code, name.strip())
            if rows and not names:
                raise ValueError
            systems = [{"systemId": code, "systemName": names[code]} for code in sorted(names)]
        except (ValueError, OSError, HTTPException) as exc:
            raise Problem("读取 CMDB 投产系统清单失败", 502) from exc
        cache.set(key, systems, 300)
        return systems
    finally:
        _directory_lock.release()
