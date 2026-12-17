"""Outbound checks for a gateway supplied in the model settings UI."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPSConnection
from ipaddress import ip_address
import json
import os
import re
import socket
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

from .assistant_failures import GatewayFailure
from .http import Problem, require

_ALLOWED_QUERY_KEYS = frozenset({"api-version", "api_version"})
_QUERY_VAL_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")


def _local_deployment(parsed):
    # Only an explicitly provisioned local model may use a loopback port.
    key = "ASSISTANT_LLM_URL" if "ASSISTANT_LLM_URL" in os.environ or "ASSISTANT_LLM_API_KEY" in os.environ else "OPENAI_BASE_URL"
    try:
        local = urlsplit(os.environ.get(key, "").strip())
        return (local.scheme, local.hostname, local.port) == (parsed.scheme, parsed.hostname, parsed.port)
    except ValueError:
        return False


def _address_error(address, parsed):
    ip = ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback:
        return None if _local_deployment(parsed) else "本机模型地址须与部署配置一致"
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved:
        return "模型网关不能使用特殊地址，请核对服务地址"
    # The site's HTTP setting does not determine how internal gateways are routed.
    return None


def validate_address(raw):
    message = "请填写有效的 HTTP 或 HTTPS 模型地址，不含账号、非法查询参数或片段"
    require(0 < len(raw) <= 512 and raw.isascii() and re.fullmatch(r"[a-zA-Z0-9.\[\]:/_~?&=-]+", raw), message)
    try:
        url = urlsplit(raw)
        host, port = url.hostname, url.port
    except ValueError as exc:
        raise Problem(message) from exc
    require(url.scheme in ("https", "http") and host and port != 0 and not url.netloc.endswith(":")
            and not url.fragment and not set(url.path.split("/")).intersection({".", ".."})
            and "//" not in url.path, message)
    if url.query:
        pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=False)
        require(pairs and len(pairs) <= 4 and all(
            k.lower() in _ALLOWED_QUERY_KEYS and _QUERY_VAL_RE.fullmatch(v) for k, v in pairs
        ), message)
    try:
        ip = ip_address(host)
    except ValueError:
        require(len(host) <= 253 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")) and not host.split(".")[-1].isdigit(), message)
        require(host != "localhost" or _local_deployment(url), "本机模型地址须与部署配置一致")
    else:
        error = _address_error(ip, url)
        if error:
            raise Problem(error)
    return raw if url.query else raw.rstrip("/")


def unsupported_tools(message):
    """Classify explicit gateway parameter errors, never generated answer text."""
    text = str(message).lower()
    return (any(field in text for field in ("tools", "tool_choice", "tool calling", "function calling", "工具调用"))
            and any(reason in text for reason in (
                "unsupported", "not supported", "does not support", "not support", "not allowed",
                "unknown parameter", "unexpected", "unrecognized", "extra inputs are not permitted", "不支持",
            )))


def _classify_http_error(status, response):
    """Map an upstream error body to an allowlisted diagnostic code without leaking body text."""
    code = None
    retry_after = None
    try:
        hdrs = getattr(response, "headers", None)
        ra = hdrs.get("Retry-After") if hdrs and hasattr(hdrs, "get") else None
        if isinstance(ra, str) and ra.strip().isdigit():
            retry_after = max(1, min(300, int(ra.strip())))
    except Exception:
        pass
    try:
        raw = response.read(4096)
    except Exception:
        raw = b""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return code, retry_after
    text = raw.decode("utf-8", errors="ignore")
    lower = text.lower()
    err_type = ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                err_type = f"{err.get('code', '')} {err.get('type', '')} {err.get('param', '')} {err.get('message', '')}".lower()
            elif isinstance(err, str):
                err_type = err.lower()
    except ValueError:
        pass
    haystack = err_type or lower
    if status == 429 and any(k in haystack for k in ("insufficient_quota", "quota", "balance", "credit")):
        code = "quota"
    elif status in (400, 422) and any(k in haystack for k in (
        "context_length", "maximum context", "too many tokens", "token limit", "context window"
    )):
        code = "too_large"
    elif status in (400, 404, 422) and any(k in haystack for k in (
        "model_not_found", "does not exist", "unknown model", "no such model", "model not found"
    )):
        code = "not_found"
    elif status in (400, 422) and unsupported_tools(haystack):
        code = "unsupported_tools"
    elif status in (400, 422) and any(k in haystack for k in (
        "max_tokens", "max_completion_tokens", "temperature", "unsupported_parameter", "unsupported value"
    )):
        code = "parameters"
    return code, retry_after


@contextmanager
def open_managed(req, timeout):
    # Resolve beforehand and check the connected peer as well, before any
    # Authorization header is sent. HTTPConnection never follows redirects.
    parsed = urlsplit(req.full_url)
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port, type=socket.SOCK_STREAM)
    if not addresses or any(_address_error(addr[4][0], parsed) for addr in addresses):
        raise GatewayFailure("destination")
    cls = HTTPSConnection if parsed.scheme == "https" else HTTPConnection
    conn = cls(parsed.hostname, parsed.port, timeout=timeout)
    try:
        conn.connect()
        if _address_error(conn.sock.getpeername()[0], parsed):
            raise GatewayFailure("peer")
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        conn.request(req.get_method(), target, body=req.data, headers=dict(req.header_items()))
        with conn.getresponse() as response:
            if not 200 <= response.status < 300:
                gw_code, retry_after = _classify_http_error(response.status, response)
                err = HTTPError(req.full_url, response.status, "model request failed", {}, None)
                if gw_code:
                    err.gateway_code = gw_code
                if retry_after is not None:
                    err.retry_after = retry_after
                raise err
            yield response
    finally:
        conn.close()
