"""Scripted Chat Completions boundary for tests. No application dispatch is mocked."""
import json
from contextlib import ExitStack, contextmanager
from io import BytesIO
from unittest.mock import patch

from . import assistant, assistant_settings


def site_answer(answer, *sources):
    return {"action": "answer", "answer": answer, "sources": list(sources or (1,))}


def chat_answer(answer):
    return {"action": "chat", "answer": answer}


def advice_answer(answer):
    return {"action": "advice", "answer": answer, "sources": [1]}


def native_call(name, **args):
    return {"tool_calls": [{"id": "call_1", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


@contextmanager
def mock_gateway(replies, *, config=True):
    requests = []
    script = None if callable(replies) else iter(replies)

    def respond(cfg, request, timeout):
        payload = json.loads(request.data)
        requests.append(payload)
        reply = replies(payload) if script is None else next(script, None)
        if reply is None:
            raise AssertionError(f"Unexpected gateway request #{len(requests)}")
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, dict) and "tool_calls" in reply:
            message = reply
        else:
            message = {"content": reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)}
        choice = {"message": {"role": "assistant", **message},
                  "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}
        response = BytesIO(json.dumps({"choices": [choice]}).encode())
        response.status = 200
        response.headers = {"Content-Type": "application/json"}
        return response

    with ExitStack() as stack:
        if config:
            cfg = {"managed": True, "url": "https://mock.invalid/chat/completions", "model_label": "模拟模型",
                   "model": "mock", "model_id": "mock", "revision": assistant_settings.snapshot()[1]}
            stack.enter_context(patch.object(assistant, "llm_config", return_value=cfg))
        stack.enter_context(patch.object(assistant, "_open_gateway", side_effect=respond))
        yield requests
