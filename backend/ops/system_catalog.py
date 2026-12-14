"""Read the production system directory for Jira's project-key picker."""

import hashlib
import json
import os
from http.client import HTTPException
from urllib.request import ProxyHandler, Request, build_opener

from django.core.cache import cache

from .http import Problem, endpoint
from .jira_client import NoRedirect


@endpoint("GET")
def jira_systems(request, data):
    url = os.environ.get("OPS_CMDB_SYSTEM_URL", "").strip()
    if not url:
        return {"configured": False, "systems": []}
    key = "jira-systems-" + hashlib.sha256(url.encode()).hexdigest()
    systems = cache.get(key)
    if systems is None:
        query = {
            "configData": "system_list", "page": 1000,
            "filter": "system_production_status = 投产", "fields": ["systemId", "systemName"],
        }
        try:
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
                    raise ValueError
                code, name = row.get("systemId"), row.get("systemName")
                if not isinstance(code, str) or not code.strip() or not isinstance(name, str):
                    raise ValueError
                names.setdefault(code.strip(), name.strip())
            systems = [{"systemId": code, "systemName": names[code]} for code in sorted(names)]
        except (ValueError, OSError, HTTPException) as exc:
            raise Problem("读取 CMDB 投产系统清单失败", 502) from exc
        cache.set(key, systems, 300)
    return {"configured": True, "systems": systems}
