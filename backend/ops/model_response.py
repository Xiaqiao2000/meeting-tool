"""Extract final assistant text from a bounded Chat Completions response, streaming or non-streaming."""
from http.client import HTTPException
import json
import re
from urllib.error import HTTPError

from .assistant_failures import GatewayFailure

MAX_RESPONSE_BYTES = 512 * 1024
MAX_STREAM_LINE_BYTES = 256 * 1024
MAX_STREAM_VISIBLE_BYTES = MAX_RESPONSE_BYTES
THINK_TAG = re.compile(r"<(/?)(?:think|thought|reasoning)\b[^>]*>", re.I)
_PARTIAL_OPEN = re.compile(r"<[^>\n]{0,64}$")
_NORMAL_FINISH = frozenset({None, "", "stop", "eos", "end_turn"})
_TURN_FINISH = _NORMAL_FINISH | frozenset({"tool_calls", "function_call"})
MAX_TOOL_CALLS = 8
MAX_TOOL_ARG_BYTES = 16 * 1024


def _visible_text(text):
    # Some gateways inline reasoning, even splitting the tags across chunks.
    parts = []
    depth = start = 0
    for match in THINK_TAG.finditer(text):
        if match[1]:
            if not depth:
                # A prefilled opening tag may be absent. Drop the entire prefix.
                parts.clear()
            depth = max(0, depth - 1)
        else:
            if not depth:
                parts.append(text[start:match.start()])
            depth += 1
        start = match.end()
    if depth:
        return ""
    parts.append(text[start:])
    return "".join(parts).strip()


class _ThinkStripper:
    """Incrementally strip <think>/<thought>/<reasoning> blocks across arbitrary chunk boundaries."""
    def __init__(self):
        self.depth = 0
        self.saw_tag = False
        self.pending = ""
        self.emitted_any = False

    def feed(self, chunk):
        if not chunk:
            return ""
        buf = self.pending + chunk
        self.pending = ""
        out = []
        pos = 0
        while True:
            match = THINK_TAG.search(buf, pos)
            if not match:
                break
            self.saw_tag = True
            if match[1]:
                if not self.depth:
                    # Prefilled opening tag absent: drop buffered text before closing tag if nothing yielded yet.
                    if not self.emitted_any:
                        out.clear()
                self.depth = max(0, self.depth - 1)
            else:
                if not self.depth and match.start() > pos:
                    out.append(buf[pos:match.start()])
                self.depth += 1
            pos = match.end()
        tail = buf[pos:]
        partial = _PARTIAL_OPEN.search(tail)
        if partial:
            if not self.depth and partial.start() > 0:
                out.append(tail[:partial.start()])
            self.pending = tail[partial.start():]
        else:
            if not self.depth and tail:
                out.append(tail)
        emitted = "".join(out)
        if emitted:
            self.emitted_any = True
        return emitted

    def finish(self):
        if self.depth:
            return ""
        rest = self.pending
        self.pending = ""
        if rest:
            self.emitted_any = True
        return rest


def _content(message, status, finish):
    content = message.get("content")
    if isinstance(content, str):
        return content, False
    if content is None:
        return "", False
    if not isinstance(content, list):
        raise GatewayFailure("invalid_response", status, finish)
    texts = []
    saw_thinking = False
    for part in content:
        if not isinstance(part, dict):
            raise GatewayFailure("invalid_response", status, finish)
        ptype = part.get("type")
        if ptype == "refusal":
            raise GatewayFailure("refused", status, finish)
        if ptype in ("thinking", "reasoning"):
            saw_thinking = True
            continue
        if ptype in ("text", "output_text"):
            if not isinstance(part.get("text"), str):
                raise GatewayFailure("invalid_response", status, finish)
            texts.append(part["text"])
    return "".join(texts), saw_thinking


def _events(text):
    # OpenAI-style SSE uses one JSON object per data event, with optional keepalives.
    for event in text.replace("\r\n", "\n").split("\n\n"):
        lines = [line[5:].lstrip() for line in event.split("\n") if line.startswith("data:")]
        if lines:
            yield "\n".join(lines).strip()


def _parse_chunk_obj(body, status, streaming):
    if not isinstance(body, dict):
        raise GatewayFailure("invalid_response", status)
    if body.get("error"):
        raise GatewayFailure("gateway_error", status)
    choices = body.get("choices")
    if streaming:
        # Ignore empty heartbeat/keepalive or final usage-only SSE payloads.
        if choices is None and not body:
            return "", None, False
        if choices == [] and ("usage" in body or body.get("object") in ("chat.completion.chunk", None)):
            return "", None, False
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise GatewayFailure("no_choices", status)
    choice = choices[0]
    finish = choice.get("finish_reason")
    message = choice.get("delta" if streaming else "message")
    if finish == "content_filter" or (isinstance(message, dict) and message.get("refusal")):
        raise GatewayFailure("refused", status, finish)
    if finish == "length":
        raise GatewayFailure("truncated", status, finish)
    if (finish not in _NORMAL_FINISH or not isinstance(message, dict)
            or message.get("role") not in (None, "assistant")
            or message.get("tool_calls") or message.get("function_call")):
        raise GatewayFailure("response", status, finish)
    reasoning = bool(message.get("reasoning_content") or message.get("reasoning"))
    piece, block_thinking = _content(message, status, finish)
    return piece, finish, reasoning or block_thinking


def _parse(text, status):
    streaming = text.startswith(("data:", ":", "event:"))
    chunks = _events(text) if streaming else (text,)
    parts = []
    finish = None
    reasoning = done = False
    for chunk in chunks:
        if streaming and chunk == "[DONE]":
            done = True
            break
        if streaming and not chunk:
            continue
        body = json.loads(chunk)
        piece, chunk_finish, chunk_reasoning = _parse_chunk_obj(body, status, streaming)
        if chunk_finish:
            finish = chunk_finish
        reasoning |= chunk_reasoning
        if piece:
            parts.append(piece)
    if streaming and not done and finish not in ("stop", "eos", "end_turn"):
        raise GatewayFailure("incomplete", status)
    raw = "".join(parts)
    content = _visible_text(raw)
    if not content:
        code = "reasoning_only" if reasoning or THINK_TAG.search(raw) else "empty_content"
        raise GatewayFailure(code, status, finish)
    # JSON escape sequences may decode to lone surrogates, unsafe for Django's UTF-8 response.
    content.encode("utf-8")
    return content


def _is_sse(response):
    headers = getattr(response, "headers", None) or {}
    mime = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    return mime == "text/event-stream"


def _iter_sse_events(response, status, *, max_bytes=None):
    """Yield decoded SSE data payloads incrementally with per-line size protection."""
    data_lines = []
    while True:
        try:
            line = response.readline(MAX_STREAM_LINE_BYTES + 1)
        except TimeoutError:
            raise GatewayFailure("timeout", status) from None
        except (HTTPException, OSError):
            raise GatewayFailure("incomplete", status) from None
        if not line:
            if data_lines:
                yield "\n".join(data_lines).strip()
            break
        if max_bytes is not None:
            max_bytes -= len(line)
            if max_bytes < 0:
                raise GatewayFailure("response_size", status)
        if len(line) > MAX_STREAM_LINE_BYTES:
            raise GatewayFailure("response_size", status)
        try:
            text = line.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise GatewayFailure("invalid_response", status) from None
        stripped = text.rstrip("\r\n")
        if stripped == "":
            if data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                yield payload
            continue
        if stripped.startswith(":") or stripped.startswith("event:") or stripped.startswith("id:") or stripped.startswith("retry:"):
            continue
        if stripped.startswith("data:"):
            val = stripped[5:].lstrip()
            if val == "[DONE]":
                if data_lines:
                    yield "\n".join(data_lines).strip()
                    data_lines.clear()
                yield "[DONE]"
                break
            data_lines.append(val)
            continue
        # Non-SSE payload chunk (e.g. giant malformed line without data: prefix)
        raise GatewayFailure("invalid_response", status)


def iter_completion(response):
    """Incrementally yield visible text pieces from an SSE or JSON Chat Completions response.

    Real-time strips <think>/<thought>/<reasoning> blocks and validates protocol safety.
    Raises GatewayFailure on protocol, size, timeout, truncation, refusal, or empty content errors.
    """
    status = response.status
    if not 200 <= status < 300:
        raise HTTPError("", status, "model request failed", {}, None)
    if not _is_sse(response):
        text = read_completion(response)
        if text:
            yield text
        return

    stripper = _ThinkStripper()
    finish = None
    reasoning = done = False
    visible_bytes = 0
    has_visible = False
    saw_any_event = False
    for payload in _iter_sse_events(response, status):
        saw_any_event = True
        if payload == "[DONE]":
            done = True
            break
        if not payload:
            continue
        try:
            body = json.loads(payload)
            piece, chunk_finish, chunk_reasoning = _parse_chunk_obj(body, status, True)
        except GatewayFailure:
            raise
        except (ValueError, RecursionError):
            raise GatewayFailure("invalid_response", status) from None
        if chunk_finish:
            finish = chunk_finish
        reasoning |= chunk_reasoning
        if piece:
            visible = stripper.feed(piece)
            if visible:
                try:
                    encoded = visible.encode("utf-8")
                except ValueError:
                    raise GatewayFailure("invalid_response", status) from None
                visible_bytes += len(encoded)
                if visible_bytes > MAX_STREAM_VISIBLE_BYTES:
                    raise GatewayFailure("response_size", status)
                if visible.strip():
                    has_visible = True
                yield visible

    if not saw_any_event:
        raise GatewayFailure("empty_response", status)
    if not done and finish not in ("stop", "eos", "end_turn"):
        raise GatewayFailure("incomplete", status)
    tail = stripper.finish()
    if tail:
        try:
            encoded = tail.encode("utf-8")
        except ValueError:
            raise GatewayFailure("invalid_response", status) from None
        visible_bytes += len(encoded)
        if visible_bytes > MAX_STREAM_VISIBLE_BYTES:
            raise GatewayFailure("response_size", status)
        if tail.strip():
            has_visible = True
        yield tail
    if not has_visible:
        code = "reasoning_only" if reasoning or stripper.saw_tag else "empty_content"
        raise GatewayFailure(code, status, finish)


def read_completion(response):
    status = response.status
    if not 200 <= status < 300:
        raise HTTPError("", status, "model request failed", {}, None)
    if _is_sse(response):
        parts = list(iter_completion(response))
        content = "".join(parts).strip()
        if not content:
            raise GatewayFailure("empty_content", status)
        return content
    try:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    except TimeoutError:
        raise GatewayFailure("timeout", status) from None
    except (HTTPException, OSError):
        raise GatewayFailure("incomplete", status) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise GatewayFailure("response_size", status)
    try:
        text = raw.decode("utf-8-sig").strip()
        if not text:
            raise GatewayFailure("empty_response", status)
        return _parse(text, status)
    except GatewayFailure:
        raise
    except (ValueError, RecursionError):
        raise GatewayFailure("invalid_response", status) from None


def _unique_object(pairs):
    # Duplicate filters must not silently replace a requested scope with an empty value.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def _parse_tool_arguments(raw_args):
    if isinstance(raw_args, dict):
        raw_str = json.dumps(raw_args, ensure_ascii=False)
        if len(raw_str.encode("utf-8")) > MAX_TOOL_ARG_BYTES:
            return None, raw_str[:256], "工具参数过长"
        return raw_args, raw_str, ""
    if not isinstance(raw_args, str):
        return None, json.dumps(raw_args)[:256], "工具参数应为 JSON 对象"
    if len(raw_args.encode("utf-8")) > MAX_TOOL_ARG_BYTES:
        return None, raw_args[:256], "工具参数过长"
    try:
        parsed = json.loads(raw_args, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None, raw_args, "工具参数不是合法 JSON"
    if not isinstance(parsed, dict):
        return None, raw_args, "工具参数应为 JSON 对象"
    return parsed, raw_args, ""


def _normalize_tool_call_list(raw_calls, status, finish):
    if not isinstance(raw_calls, list):
        raise GatewayFailure("invalid_response", status, finish)
    if len(raw_calls) > MAX_TOOL_CALLS:
        raise GatewayFailure("response_size", status, finish)
    out = []
    seen_ids = set()
    for idx, item in enumerate(raw_calls, 1):
        if not isinstance(item, dict):
            raise GatewayFailure("invalid_response", status, finish)
        raw_fn = item.get("function")
        if raw_fn is not None and not isinstance(raw_fn, dict):
            raise GatewayFailure("invalid_response", status, finish)
        fn = raw_fn or {}
        raw_name = fn.get("name") if "name" in fn else item.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise GatewayFailure("invalid_response", status, finish)
        name = raw_name.strip()
        call_id = item.get("id")
        if call_id is not None and not isinstance(call_id, str):
            raise GatewayFailure("invalid_response", status, finish)
        call_id = (call_id or "").strip() or f"call_{idx}"
        if call_id in seen_ids or len(call_id) > 120 or len(name) > 80:
            raise GatewayFailure("invalid_response", status, finish)
        seen_ids.add(call_id)
        raw_args = fn.get("arguments") if "arguments" in fn else item.get("arguments", "")
        try:
            call_id.encode("utf-8")
            name.encode("utf-8")
            parsed, raw_str, err = _parse_tool_arguments(raw_args)
        except (ValueError, RecursionError):
            raise GatewayFailure("invalid_response", status, finish) from None
        out.append({
            "id": call_id,
            "name": name,
            "arguments": parsed,
            "raw_arguments": raw_str,
            "parse_error": err,
        })
    return out


def _append_arg_fragment(slot, val, status, finish):
    if "invalid_arg" in slot:
        return
    if isinstance(val, str):
        if "dict_arg" in slot:
            raise GatewayFailure("invalid_response", status, finish)
        slot["arguments"].append(val)
    elif isinstance(val, dict):
        if slot["arguments"] or "dict_arg" in slot:
            raise GatewayFailure("invalid_response", status, finish)
        slot["dict_arg"] = val
    else:
        # An explicit null or array invalidates the entire call, even if more fragments arrive.
        slot["invalid_arg"] = val


def _extract_slot_arguments(slot):
    if "invalid_arg" in slot:
        return slot["invalid_arg"]
    if "dict_arg" in slot:
        return slot["dict_arg"]
    return "".join(slot["arguments"])


def _accumulate_delta_calls(acc, delta_calls, status, finish):
    if not isinstance(delta_calls, list):
        raise GatewayFailure("invalid_response", status, finish)
    if len(delta_calls) > MAX_TOOL_CALLS:
        raise GatewayFailure("response_size", status, finish)
    for pos, item in enumerate(delta_calls):
        if not isinstance(item, dict):
            raise GatewayFailure("invalid_response", status, finish)
        idx = item.get("index")
        if idx is not None and (type(idx) is not int or idx < 0):
            raise GatewayFailure("invalid_response", status, finish)
        if idx is None:
            idx = pos
        if idx >= MAX_TOOL_CALLS:
            raise GatewayFailure("response_size", status, finish)
        slot = acc.setdefault(idx, {"id": "", "name": "", "arguments": []})
        if "id" in item and item["id"] is not None:
            if not isinstance(item["id"], str):
                raise GatewayFailure("invalid_response", status, finish)
            call_id = item["id"].strip()
            if call_id:
                if slot["id"] and slot["id"] != call_id:
                    raise GatewayFailure("invalid_response", status, finish)
                slot["id"] = call_id
        raw_fn = item.get("function")
        if raw_fn is not None:
            if not isinstance(raw_fn, dict):
                raise GatewayFailure("invalid_response", status, finish)
            if "name" in raw_fn and raw_fn["name"] is not None:
                if not isinstance(raw_fn["name"], str):
                    raise GatewayFailure("invalid_response", status, finish)
                slot["name"] += raw_fn["name"]
            if "arguments" in raw_fn:
                _append_arg_fragment(slot, raw_fn["arguments"], status, finish)


def _accumulate_delta_function_call(fn_acc, fc, status, finish):
    if not isinstance(fc, dict):
        raise GatewayFailure("invalid_response", status, finish)
    fn_acc["seen"] = True
    if "name" in fc and fc["name"] is not None:
        if not isinstance(fc["name"], str):
            raise GatewayFailure("invalid_response", status, finish)
        fn_acc["name"] += fc["name"]
    if "arguments" in fc:
        _append_arg_fragment(fn_acc, fc["arguments"], status, finish)


def _parse_turn_chunk(body, status, streaming, *, reasoning_parts=None):
    if not isinstance(body, dict):
        raise GatewayFailure("invalid_response", status)
    if body.get("error"):
        raise GatewayFailure("gateway_error", status)
    choices = body.get("choices")
    if streaming:
        if choices is None and not body:
            return "", None, False, None, None
        if choices == [] and ("usage" in body or body.get("object") in ("chat.completion.chunk", None)):
            return "", None, False, None, None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise GatewayFailure("no_choices", status)
    choice = choices[0]
    finish = choice.get("finish_reason")
    message = choice.get("delta" if streaming else "message")
    if finish == "content_filter" or (isinstance(message, dict) and message.get("refusal")):
        raise GatewayFailure("refused", status, finish)
    if finish == "length":
        raise GatewayFailure("truncated", status, finish)
    if finish not in _TURN_FINISH or not isinstance(message, dict) or message.get("role") not in (None, "assistant"):
        raise GatewayFailure("response", status, finish)
    trace = message.get("reasoning_content")
    reasoning = bool(trace or message.get("reasoning"))
    if reasoning_parts is not None and isinstance(trace, str) and trace:
        reasoning_parts.append(trace)
    piece, block_thinking = _content(message, status, finish)
    tool_calls = message.get("tool_calls")
    function_call = message.get("function_call")
    if tool_calls and function_call is not None:
        raise GatewayFailure("invalid_response", status, finish)
    return piece, finish, reasoning or block_thinking, tool_calls, function_call


def _finalize_delta_calls(acc, fn_acc, status, finish):
    if acc and fn_acc.get("seen"):
        raise GatewayFailure("invalid_response", status, finish)
    raw_calls = []
    for idx in sorted(acc):
        slot = acc[idx]
        raw_calls.append({
            "id": slot["id"] or f"call_{idx + 1}",
            "function": {"name": slot["name"].strip(), "arguments": _extract_slot_arguments(slot)},
        })
    if not raw_calls and fn_acc.get("seen"):
        raw_calls.append({
            "id": "call_1",
            "function": {"name": fn_acc["name"].strip(), "arguments": _extract_slot_arguments(fn_acc)},
        })
    if not raw_calls:
        return []
    return _normalize_tool_call_list(raw_calls, status, finish)


def read_turn(response, *, include_reasoning=False):
    """Parse visible text and tool calls. Opt-in replay is restricted to native tool turns."""
    status = response.status
    if not 200 <= status < 300:
        raise HTTPError("", status, "model request failed", {}, None)

    parts = []
    finish = None
    reasoning = False
    reasoning_parts = [] if include_reasoning else None
    native_calls = False
    done = False
    delta_calls = {}
    delta_fn = {"name": "", "arguments": [], "seen": False}
    final_tool_calls = []

    if _is_sse(response):
        saw_any = False
        visible_bytes = 0
        for payload in _iter_sse_events(response, status, max_bytes=MAX_RESPONSE_BYTES):
            saw_any = True
            if payload == "[DONE]":
                done = True
                break
            if not payload:
                continue
            try:
                body = json.loads(payload, object_pairs_hook=_unique_object)
                piece, chunk_finish, chunk_reasoning, tc, fc = _parse_turn_chunk(
                    body, status, True, reasoning_parts=reasoning_parts)
            except GatewayFailure:
                raise
            except (ValueError, RecursionError):
                raise GatewayFailure("invalid_response", status) from None
            if chunk_finish:
                finish = chunk_finish
            reasoning |= chunk_reasoning
            if piece:
                visible_bytes += len(piece.encode("utf-8", errors="ignore"))
                if visible_bytes > MAX_STREAM_VISIBLE_BYTES:
                    raise GatewayFailure("response_size", status)
                parts.append(piece)
            if tc is not None:
                _accumulate_delta_calls(delta_calls, tc, status, finish)
            if fc is not None:
                _accumulate_delta_function_call(delta_fn, fc, status, finish)
        if not saw_any:
            raise GatewayFailure("empty_response", status)
        if not done and finish not in ("stop", "eos", "end_turn", "tool_calls", "function_call"):
            raise GatewayFailure("incomplete", status)
        final_tool_calls = _finalize_delta_calls(delta_calls, delta_fn, status, finish)
        native_calls = bool(delta_calls)
    else:
        try:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        except TimeoutError:
            raise GatewayFailure("timeout", status) from None
        except (HTTPException, OSError):
            raise GatewayFailure("incomplete", status) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise GatewayFailure("response_size", status)
        try:
            text = raw.decode("utf-8-sig").strip()
            if not text:
                raise GatewayFailure("empty_response", status)
            streaming = text.startswith(("data:", ":", "event:"))
            chunks = _events(text) if streaming else (text,)
            for chunk in chunks:
                if streaming and chunk == "[DONE]":
                    done = True
                    break
                if streaming and not chunk:
                    continue
                body = json.loads(chunk, object_pairs_hook=_unique_object)
                piece, chunk_finish, chunk_reasoning, tc, fc = _parse_turn_chunk(
                    body, status, streaming, reasoning_parts=reasoning_parts)
                if chunk_finish:
                    finish = chunk_finish
                reasoning |= chunk_reasoning
                if piece:
                    parts.append(piece)
                if streaming:
                    if tc is not None:
                        _accumulate_delta_calls(delta_calls, tc, status, finish)
                    if fc is not None:
                        _accumulate_delta_function_call(delta_fn, fc, status, finish)
                else:
                    if tc is not None:
                        final_tool_calls = _normalize_tool_call_list(tc, status, finish)
                        native_calls = bool(final_tool_calls)
                    if not final_tool_calls and fc is not None:
                        if not isinstance(fc, dict):
                            raise GatewayFailure("invalid_response", status, finish)
                        final_tool_calls = _normalize_tool_call_list([{"id": "call_1", "function": fc}], status, finish)
            if streaming:
                if not done and finish not in ("stop", "eos", "end_turn", "tool_calls", "function_call"):
                    raise GatewayFailure("incomplete", status)
                final_tool_calls = _finalize_delta_calls(delta_calls, delta_fn, status, finish)
                native_calls = bool(delta_calls)
        except GatewayFailure:
            raise
        except (ValueError, RecursionError):
            raise GatewayFailure("invalid_response", status) from None

    if finish in ("tool_calls", "function_call") and not final_tool_calls:
        raise GatewayFailure("invalid_response", status, finish)
    raw_text = "".join(parts)
    content = _visible_text(raw_text)
    if content:
        try:
            content.encode("utf-8")
        except ValueError:
            raise GatewayFailure("invalid_response", status, finish) from None
    if not content and not final_tool_calls:
        code = "reasoning_only" if reasoning or THINK_TAG.search(raw_text) else "empty_content"
        raise GatewayFailure(code, status, finish)
    turn = {"content": content, "tool_calls": final_tool_calls, "finish": finish}
    if native_calls and reasoning_parts:
        trace = "".join(reasoning_parts)
        try:
            trace.encode("utf-8")
        except ValueError:
            raise GatewayFailure("invalid_response", status, finish) from None
        turn["reasoning_content"] = trace
    return turn
