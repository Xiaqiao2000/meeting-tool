"""One Chat Completions request path for text, connection probes and tool turns."""
from contextlib import contextmanager
import json
import math
import time
from urllib.request import Request

from . import model_response


def _wire_messages(messages, *, replay):
    # Conversation history is reconstructed upstream from signed role/content
    # pairs. Only this request's native assistant tool messages may carry traces.
    wire = []
    for message in messages:
        if "reasoning_content" in message and not (
            replay and message.get("role") == "assistant" and message.get("tool_calls")
            and isinstance(message["reasoning_content"], str)
        ):
            message = {k: v for k, v in message.items() if k != "reasoning_content"}
        wire.append(message)
    return wire


@contextmanager
def _response(cfg, messages, *, tools=None, probe=False, deadline=None):
    from . import assistant

    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError
    # A managed connection may deliberately leave model routing to the gateway.
    # Deployment settings retain their historical /models discovery and fallback.
    managed = cfg.get("managed")
    model_name = cfg["model"] if managed else assistant._probe_first_model(cfg)
    cfg["resolved_model"] = model_name
    payload = {"messages": _wire_messages(messages, replay=tools and cfg.get("reasoning"))}
    if model_name:
        payload["model"] = model_name
    if not managed and not cfg.get("reasoning"):
        payload["temperature"] = 0.2
    if probe:
        payload["max_tokens"] = 4096
    if tools:
        payload.update(tools=tools, tool_choice="auto")

    headers = {"Content-Type": "application/json", "Connection": "close"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = Request(cfg["url"], data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                  headers=headers, method="POST")
    timeout = float(cfg.get("timeout", 15.0))
    if deadline is not None:
        timeout = min(timeout, math.ceil(deadline - time.monotonic()))
        if timeout <= 0:
            raise TimeoutError
    with assistant._open_gateway(cfg, req, timeout) as response:
        yield response
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError


def _redact_key(cfg, text):
    key = cfg.get("api_key")
    return text.replace(key, "[已脱敏]") if key else text


def request_completion(cfg, messages, *, probe=False):
    """Text-only callers must not treat a tool call as a completed answer."""
    with _response(cfg, messages, probe=probe) as response:
        content = model_response.read_completion(response)
    return _redact_key(cfg, content)


def request_turn(cfg, messages, *, tools=None, deadline=None):
    """Return a single model turn. Never persist intermediate reasoning."""
    with _response(cfg, messages, tools=tools, deadline=deadline) as response:
        turn = model_response.read_turn(response, include_reasoning=bool(tools and cfg.get("reasoning")))
    # The caller sanitizes decoded values, preserving any JSON delimiters.
    turn["content"] = _redact_key(cfg, turn["content"])
    if "reasoning_content" in turn:
        turn["reasoning_content"] = _redact_key(cfg, turn["reasoning_content"])
    return turn
