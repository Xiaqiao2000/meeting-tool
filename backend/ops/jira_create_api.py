"""Production Jira gateway. Both endpoints take a flat JSON object via POST."""

import json
import os
import re
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .jira_client import Client, JiraError, NoRedirect
from .runtime_log import event

CONFIG_ENV = "OPS_JIRA_CREATE_CONFIG"
_last_config = None
_config_lock = Lock()

DEFAULT_PROJECT_KEY = "YWFW"
PROJECT_KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{0,97}")
READBACK_FAILED = "Jira 状态查询失败，请稍后刷新查看"
SUPPORT_CATEGORIES = (
    "应急支持",
    "批次支持及处置",
    "脚本开发",
    "监控&配置优化",
    "监控告警分析",
    "特殊技术用户授权操作",
)


def direct_configured():
    """Check the local adapter configuration without making any network requests."""
    if not os.environ.get("OPS_JIRA_CONFIG"):
        return False
    try:
        Client()
    except JiraError:
        return False
    return True


def gateway_enabled():
    return bool(os.environ.get(CONFIG_ENV))


def _config():
    try:
        config = json.loads(Path(os.environ[CONFIG_ENV]).read_text(encoding="utf-8"))
    except (OSError, KeyError, ValueError):
        raise JiraError("请检查生产 Jira 接口配置文件", reason="configuration") from None
    if not isinstance(config, dict):
        raise JiraError("生产 Jira 接口配置须为 JSON 对象", reason="configuration")
    return config


def create_url_configured():
    global _last_config
    if not gateway_enabled():
        return False
    try:
        url = _config().get("url")
        ready = isinstance(url, str) and bool(url.strip())
    except JiraError:
        ready = False
    with _config_lock:
        if _last_config != ready:
            event("web", "jira.create_config", "INFO" if ready else "WARNING", configured=ready)
            _last_config = ready
    return ready


def _receipt_data(result, *, query, unknown):
    """Detect each receipt independently. Never retry a POST to negotiate protocol."""
    def invalid(reason):
        raise JiraError(unknown, not query, reason=reason if query else "response_schema")

    if not isinstance(result, dict):
        invalid("query_envelope")
    modern = "code" in result or "data" in result
    legacy = "retCode" in result or "retData" in result
    if modern and legacy:
        invalid("query_mixed_envelope")
    if not modern and not legacy:
        invalid("query_envelope")

    code = result.get("code" if modern else "retCode")
    if type(code) is not (str if modern else int):
        invalid("query_code_invalid")
    if code != ("0000" if modern else 200):
        # Upstream error strings may contain private data. Only expose short numeric codes.
        safe = str(code) if re.fullmatch(r"[0-9]{1,6}", str(code)) else ""
        if query:
            reason = "query_business_error" + ("_" + safe if safe else "")
            raise JiraError(unknown, reason=reason)
        detail = f"生产 Jira 返回业务码 {safe}。" if safe else ""
        raise JiraError(detail + unknown, True, reason="business_" + (safe or "error"))

    data = result.get("data" if modern else "retData")
    if not isinstance(data, dict):
        invalid("query_data_invalid")
    return data


def _post(url, body, request_id=None, *, query=False):
    try:
        parsed = urlsplit(url)
        if (
            not isinstance(url, str)
            or parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.port == 0
        ):
            raise ValueError
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if request_id:
            headers["X-Request-ID"] = request_id
        request = Request(
            url,
            method="POST",
            headers=headers,
            data=json.dumps(body, ensure_ascii=False).encode(),
        )
    except (AttributeError, TypeError, ValueError):
        raise JiraError("请配置生产 Jira 接口的完整 URL", reason="configuration") from None

    unknown = (
        f"建单结果待核实，请按请求编号 {request_id} 核对生产接口日志"
        if request_id
        else "生产 Jira 查询结果无效"
    )
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=10) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise JiraError(unknown, bool(request_id), reason="response_size")
        result = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        message = f"生产 Jira 接口返回 HTTP {exc.code}"
        if not request_id or exc.code in (400, 401, 403, 404, 405, 415, 422):
            raise JiraError(message, reason=f"http_{exc.code}") from None
        raise JiraError(f"{message}。{unknown}", True, reason=f"http_{exc.code}") from None
    except (OSError, URLError, HTTPException):
        raise JiraError(unknown, bool(request_id), reason="transport") from None
    except (ValueError, RecursionError):
        raise JiraError(unknown, bool(request_id), reason="invalid_json") from None

    return _receipt_data(result, query=query, unknown=unknown)


def create_issue(job, *, request_id=None):
    if request_id is None:
        request_id = job.todo.link_label.hex
    if job.verify_only:
        raise JiraError(
            f"建单结果待核实，请按请求编号 {request_id} 核对生产接口日志", True
        )

    config = _config()
    payload = job.payload
    project = payload["project_key"]
    # Keep queued jobs unchanged. Select a single outgoing field before sending.
    system_field = config.get("create_system_field", "systemId")
    if system_field not in ("systemId", "project_key"):
        raise JiraError("请检查 Jira 配置项 create_system_field", reason="configuration")
    accounts = config.get("assigneeAccounts", {})
    if not isinstance(accounts, dict):
        raise JiraError("请检查生产 Jira 账号映射")
    owner = accounts.get(payload["jira_assignee"], payload["jira_assignee"])
    reporter = accounts.get(payload["reporter"], payload["reporter"])
    if not all(isinstance(v, str) and v.strip() for v in (owner, reporter)):
        raise JiraError("请检查生产 Jira 账号映射")

    data = _post(
        config.get("url"),
        {
            system_field: project,
            "issue_type": "运维支持-" + payload["category"],
            "summary": payload["title"],
            "description": payload["description"],
            "original_estimate": payload["original_estimate"],
            "start_date": payload["start_date"],
            "end_date": payload["end_date"],
            "assignee": owner,
            "reporter": reporter,
        },
        request_id,
    )
    key = data.get("key")
    if (
        not isinstance(key, str)
        or len(key) > 100
        or not re.fullmatch(re.escape(project) + r"-[0-9]+", key)
    ):
        raise JiraError(
            f"生产 Jira 返回的工单号无效，请按请求编号 {request_id} 核对", True, reason="create_key_invalid"
        )
    return key


def _issue_text(value, limit):
    if not isinstance(value, str) or len(value) > limit or not value.strip():
        return ""
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", value):
        return ""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return ""
    return value


def _read_issue(key):
    data = _post(_config().get("query_url"), {"issue_key": key, "format": "yes"}, query=True)
    if data.get("工单号") != key:
        raise JiraError("生产 Jira 查询返回的工单号不符", reason="key_mismatch")
    # Formatted issues expose a display name only. Never grant access by name
    # or retain an account from a previous assignment.
    return data, {
        "jira_status": _issue_text(data.get("状态"), 100),
        "jira_assignee_account": "",
        "jira_assignee_name": _issue_text(data.get("经办人"), 255),
    }


def issue_status(key):
    fields = _read_issue(key)[1]
    if not fields["jira_status"]:
        raise JiraError("生产 Jira 查询缺少有效状态", reason="query_status_invalid")
    return fields


def verification_issue(key, request_id, title):
    """Look up an existing issue without creating it or exposing the full gateway reply."""
    data, fields = _read_issue(key)
    # Formatted replies do not guarantee a title or original creation request ID.
    # A query trace ID must never be mistaken for the ID of the creation request.
    subject = _issue_text(data.get("标题"), 255)
    if "建单请求编号" in data and data["建单请求编号"] != request_id:
        raise JiraError("工单的建单请求编号不匹配，请核对工单号", reason="request_mismatch")
    # Preserve a confirmed creation receipt even if the title was edited later.
    mismatch = ""
    if "标题" in data and (not subject or subject.strip() != title.strip()):
        mismatch = "工单标题与原建单标题不一致，请核对工单号"
    project = key.rsplit("-", 1)[0]
    if any(data[field] != project for field in ("systemId", "系统ID", "project_key") if field in data):
        mismatch = "工单所属系统不匹配，请核对工单号"
    return {
        "jira_key": key, "title": subject, "request_matched": "建单请求编号" in data,
        "mismatch": mismatch,
        "jira_status": fields["jira_status"], "jira_assignee_name": fields["jira_assignee_name"],
    }
