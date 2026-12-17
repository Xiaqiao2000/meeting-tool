"""In-memory Chat Completions transport tests, independent of Django and the model gateway."""
import json
from io import BytesIO
from unittest import TestCase

from .assistant_failures import GatewayFailure
from .model_response import (
    MAX_RESPONSE_BYTES, MAX_STREAM_LINE_BYTES, MAX_TOOL_ARG_BYTES, MAX_TOOL_CALLS, read_completion, read_turn,
)


def response(body, mime="application/json"):
    stream = BytesIO(body.encode("utf-8"))
    stream.status = 200
    stream.headers = {"Content-Type": mime}
    return stream


def message(body, finish="tool_calls"):
    return response(json.dumps({"choices": [{"message": body, "finish_reason": finish}]}, ensure_ascii=False))


def stream(*deltas, finish="tool_calls", done=True, mime="text/event-stream"):
    choices = [{"delta": d} for d in deltas]
    if finish:
        choices.append({"delta": {}, "finish_reason": finish})
    frames = [json.dumps({"choices": [c]}, ensure_ascii=False) for c in choices]
    if done:
        frames.append("[DONE]")
    return response("".join(f"data: {frame}\r\n\r\n" for frame in frames), mime)


def call(arguments, ident="first", name="search_notes"):
    return {"type": "function", "id": ident, "function": {"name": name, "arguments": arguments}}


class AssistantProtocolTests(TestCase):
    def assert_failure(self, source, code):
        with self.assertRaises(GatewayFailure) as error:
            read_turn(source)
        self.assertEqual((error.exception.code, error.exception.status), (code, 200))

    def test_message_preserves_text_ids_and_explicit_empty_objects(self):
        source = message({"role": "assistant", "content": "<think>隐藏</think>查阅记录",
                          "tool_calls": [call("{}"), call({}, "second")]})
        turn = read_turn(source)
        self.assertEqual((turn["content"], turn["finish"]), ("查阅记录", "tool_calls"))
        self.assertEqual(turn["tool_calls"], [
            {"name": "search_notes", "id": ident, "arguments": {}, "raw_arguments": "{}", "parse_error": ""}
            for ident in ("first", "second")
        ])

    def test_interleaved_deltas_join_by_index_including_without_sse_header(self):
        first = {"tool_calls": [{"index": 0, **call("", name="search_")},
                                {"index": 1, **call("{", "second", "list_projects")}]}
        second = {"tool_calls": [{"index": 1, "function": {"arguments": "}"}},
                                 {"index": 0, "function": {"name": "notes", "arguments": '{"keyword":"例'}}]}
        third = {"tool_calls": [{"index": 0, "function": {"arguments": '会"}'}}]}
        for mime in ("text/event-stream; charset=utf-8", "application/json"):
            with self.subTest(mime=mime):
                turn = read_turn(stream(first, second, third, mime=mime))
                self.assertEqual([(c["id"], c["name"], c["arguments"]) for c in turn["tool_calls"]],
                                 [("first", "search_notes", {"keyword": "例会"}), ("second", "list_projects", {})])
                self.assertEqual(turn["tool_calls"][0]["raw_arguments"], '{"keyword":"例会"}')

    def test_legacy_function_call_supports_explicit_empty_object(self):
        fn = {"name": "list_projects", "arguments": "{}"}
        sources = [message({"function_call": fn}, "function_call"),
                   message({"function_call": fn, "tool_calls": []}, "function_call"),
                   stream({"function_call": {"name": "list_projects", "arguments": "{"}},
                          {"function_call": {"arguments": "}"}}, finish="function_call", done=False)]
        for source in sources:
            self.assertEqual(read_turn(source)["tool_calls"], [
                {"id": "call_1", "name": "list_projects", "arguments": {}, "raw_arguments": "{}", "parse_error": ""}
            ])

    def test_invalid_arguments_cannot_become_unfiltered_queries(self):
        for args in (None, [], False, 0, "", "  ", "null", "[]", '""', '{"keyword":', '{"keyword":"例会","keyword":""}',
                     '{"filter":{"x":1,"x":2}}'):
            body = {"tool_calls": [call(args)]}
            legacy = {"function_call": call(args)["function"]}
            for source in (message(body), stream(body), message(legacy, "function_call"),
                           stream(legacy, finish="function_call")):
                with self.subTest(args=args, mime=source.headers["Content-Type"]):
                    item, = read_turn(source)["tool_calls"]
                    self.assertIsNone(item["arguments"])
                    self.assertTrue(item["parse_error"])

    def test_missing_arguments_and_invalid_fragments_never_default_to_empty_object(self):
        missing = {"tool_calls": [{"function": {"name": "search_notes"}}]}
        for source in (message(missing), stream(missing),
                       stream({"tool_calls": [call(None)]}, {"tool_calls": [{"function": {"arguments": "{}"}}]})):
            item, = read_turn(source)["tool_calls"]
            self.assertIsNone(item["arguments"])
            self.assertTrue(item["parse_error"])

    def test_duplicate_keys_in_object_arguments_are_not_overwritten(self):
        body = '{"tool_calls":[{"function":{"name":"search_notes","arguments":{"keyword":"例会","keyword":""}}}]}'
        self.assert_failure(response('{"choices":[{"message":' + body + '}]}'), "invalid_response")
        self.assert_failure(response('data: {"choices":[{"delta":' + body + '}]}\n\ndata: [DONE]\n\n',
                                     "text/event-stream"), "invalid_response")

    def test_duplicate_and_conflicting_ids_fail_before_any_call_is_returned(self):
        duplicate = {"tool_calls": [call("{}"), call("{}", " first ")]}
        conflict = stream({"tool_calls": [call("{")]}, {"tool_calls": [{"id": "second", "function": {"arguments": "}"}}]})
        collision = {"tool_calls": [call("{}", "call_2"), call("{}", None)]}
        for source in (message(duplicate), stream(duplicate), conflict, message(collision), stream(collision)):
            self.assert_failure(source, "invalid_response")

    def test_truncation_and_incomplete_stream_discard_plausible_calls(self):
        body = {"tool_calls": [call("{}")]}
        self.assert_failure(message(body, "length"), "truncated")
        self.assert_failure(stream(body, finish="length"), "truncated")
        self.assert_failure(stream(body, finish=None, done=False), "incomplete")
        self.assert_failure(message({"content": "正在查询"}), "invalid_response")

    def test_argument_limit_counts_utf8_bytes_after_reassembly(self):
        prefix = '{"keyword":"例会'
        tail = '"}'
        payload = prefix + "a" * (MAX_TOOL_ARG_BYTES - len((prefix + tail).encode()))
        for extra in ("", "字"):
            args = payload + extra + tail
            for source in (message({"tool_calls": [call(args)]}),
                           stream({"tool_calls": [call(payload)]}, {"tool_calls": [{"function": {"arguments": extra + tail}}]})):
                item, = read_turn(source)["tool_calls"]
                if extra:
                    self.assertIsNone(item["arguments"])
                    self.assertTrue(item["parse_error"])
                else:
                    self.assertEqual(item["arguments"], json.loads(args))

    def test_excess_calls_or_response_bytes_cannot_silently_truncate(self):
        calls = [call("{}", str(i)) for i in range(MAX_TOOL_CALLS + 1)]
        self.assert_failure(message({"tool_calls": calls}), "response_size")
        self.assert_failure(stream({"tool_calls": calls}), "response_size")
        self.assert_failure(message({"tool_calls": [call("x" * MAX_RESPONSE_BYTES)]}), "response_size")
        self.assert_failure(stream({"tool_calls": [call("x" * MAX_STREAM_LINE_BYTES)]}), "response_size")
        part = "x" * (MAX_RESPONSE_BYTES // 4)
        self.assert_failure(stream({"tool_calls": [call(part)]},
                                   *[{"tool_calls": [{"function": {"arguments": part}}]}] * 3), "response_size")

    def test_text_only_and_tools_remain_separate(self):
        for reader in (read_turn, read_completion):
            result = reader(stream({"content": "<thi"}, {"content": "nk>略</think>正文"}, finish="stop"))
            self.assertEqual(result["content"] if reader is read_turn else result, "正文")
        with self.assertRaises(GatewayFailure):
            read_completion(message({"tool_calls": [call("{}")]}))
