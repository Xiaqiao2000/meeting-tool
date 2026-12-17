"""Probe a managed connection with a fixed, synthetic conversation and one inert tool."""
import json
import time
from datetime import datetime
from http.client import HTTPException
from urllib.error import HTTPError

from django.utils import timezone

from .assistant_failures import GatewayFailure, report_failure
from .model_response import _unique_object

TOOL_MODES = ("auto", "native", "compat", "text")
CHECKS = ("chat", "markdown", "native", "compat", "tool_result", "follow_up")
MAX_CALLS = 6
MAX_SECONDS = 60
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_demo",
        "description": "查询虚构演练站点的校验码。",
        "parameters": {
            "type": "object", "properties": {"station": {"type": "string"}},
            "required": ["station"], "additionalProperties": False,
        },
    },
}
ARGS = {"station": "Q7"}
ACTION = {"action": "call_tools", "calls": [{"tool": "lookup_demo", "args": ARGS}]}
RESULT = {"code": "ZX-6439"}


def valid_capabilities(value):
    if not isinstance(value, dict) or value.keys() != {"recommended", "checks", "checked_at"}:
        return False
    checks = value["checks"]
    if (value["recommended"] not in TOOL_MODES[1:] or not isinstance(checks, dict)
            or checks.keys() != set(CHECKS) or checks["chat"] is not True
            or any(v is not None and type(v) is not bool for v in checks.values())):
        return False
    try:
        return datetime.fromisoformat(value["checked_at"]).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _native_request(turn, reasoning):
    calls = turn.get("tool_calls") or []
    if len(calls) != 1:
        return None
    call = calls[0]
    if call.get("parse_error") or call.get("name") != "lookup_demo" or call.get("arguments") != ARGS:
        return None
    # Rebuild from the fixture. Never repeat unsolicited assistant content or execute a real tool.
    reply = {"role": "assistant", "content": "", "tool_calls": [{
        "id": call["id"], "type": "function",
        "function": {"name": "lookup_demo", "arguments": json.dumps(ARGS)},
    }]}
    if reasoning and turn.get("reasoning_content"):
        reply["reasoning_content"] = turn["reasoning_content"]
    return [reply, {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(RESULT)}]


def _compat_request(turn):
    if turn.get("tool_calls"):
        return None
    try:
        action = json.loads(turn["content"], object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None
    if action != ACTION:
        return None
    return [
        {"role": "assistant", "content": json.dumps(ACTION)},
        {"role": "user", "content": "lookup_demo 执行结果：" + json.dumps(RESULT) + "。只回复 code 的值。"},
    ]


def detect(cfg, verify):
    from .model_transport import request_turn

    started = time.monotonic()
    deadline = started + min(cfg["timeout"], MAX_SECONDS)
    checks = dict.fromkeys(CHECKS)
    calls = 0

    def ask(messages, tools=None):
        nonlocal calls
        verify()
        if calls >= MAX_CALLS or time.monotonic() >= deadline:
            raise TimeoutError
        calls += 1
        try:
            turn = request_turn(cfg, messages, tools=tools, deadline=deadline)
        finally:
            verify()
        if time.monotonic() >= deadline:
            raise TimeoutError
        return turn

    def verify_tool(mode):
        native = mode == "native"
        prompt = "请调用 lookup_demo 查询虚构演练站点 Q7 的校验码，参数 station 为 Q7。收到工具结果后只回复 code 的值。"
        if not native:
            prompt += ('本轮只输出调用 JSON，格式为 {"action":"call_tools","calls":'
                       '[{"tool":"lookup_demo","args":{"station":"站点代号"}}]}，将站点代号替换成实际参数。')
        messages = [{"role": "user", "content": prompt}]
        tools = [TOOL] if native else None
        try:
            turn = ask(messages, tools)
            exchange = _native_request(turn, cfg.get("reasoning")) if native else _compat_request(turn)
            checks[mode] = bool(exchange)
            if not exchange:
                return False
            reply = ask(messages + exchange, tools)
        except HTTPError as exc:
            # A gateway may reject either the tools field or the subsequent tool role.
            if (not native or exc.code not in (400, 422)
                    or getattr(exc, "gateway_code", None) not in (None, "parameters", "unsupported_tools")):
                raise
            checks["tool_result" if checks[mode] else mode] = False
            return False
        checks["tool_result"] = not reply.get("tool_calls") and reply["content"].strip() == RESULT["code"]
        return checks["tool_result"]

    ok, recommended, notice = False, "text", ""
    try:
        first = {"role": "user", "content": "记住虚构站点代号 Q7。这一轮只回复 Markdown 加粗的 OK，不要重复代号。"}
        turn = ask([first])
        checks["chat"] = not turn.get("tool_calls") and bool(turn["content"].strip())
        if not checks["chat"]:
            raise GatewayFailure("empty_content")
        checks["markdown"] = turn["content"].strip() in ("**OK**", "__OK__")
        follow = ask([first, {"role": "assistant", "content": "**OK**" if checks["markdown"] else "OK"},
                      {"role": "user", "content": "刚才的虚构站点代号是什么？只回复代号。"}])
        checks["follow_up"] = not follow.get("tool_calls") and follow["content"].strip() == ARGS["station"]
        if verify_tool("native"):
            recommended = "native"
        elif verify_tool("compat"):
            recommended = "compat"
            if checks["native"]:
                notice = "原生工具调用成功，但结果回传未通过。已验证文本兼容模式可用。"
        else:
            notice = "工具调用或结果回传未通过，请核对网关的工具支持，或选择纯文本模式。"
        ok = True
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError) as exc:
        notice, _ = report_failure(cfg, started, scene="settings", action="detect", outcome="未更改当前配置", exc=exc)
    return {
        "ok": ok, "elapsed_ms": round((time.monotonic() - started) * 1000), "calls": calls,
        "capabilities": {"recommended": recommended, "checks": checks, "checked_at": timezone.now().isoformat()},
        "notice": notice,
    }
