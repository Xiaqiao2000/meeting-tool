"""Request and response contracts with an in-memory gateway and no database."""
import json
from unittest.mock import patch

from django.test import SimpleTestCase

from . import assistant, model_transport
from .assistant_failures import GatewayFailure
from .model_response import read_turn
from .test_assistant_protocol import call, message, response, stream


class ModelTransportTests(SimpleTestCase):
    def setUp(self):
        self.gateway = self.enterContext(patch.object(assistant, "_open_gateway"))
        self.cfg = dict(managed=True, url="https://gateway.invalid/v1/chat/completions",
                        model="", api_key="synthetic-key", timeout=8, reasoning=True)
        self.messages = [{"role": "user", "content": "查询任务"}]
        self.tools = [{"type": "function", "function": {"name": "search_notes",
                                                        "parameters": {"type": "object"}}}]

    def payload(self, index=-1):
        return json.loads(self.gateway.call_args_list[index].args[1].data)

    def test_managed_blank_id_omitted_for_probe_text_and_native_tools(self):
        self.gateway.side_effect = [message({"content": "正常"}, "stop") for _ in range(3)]
        with patch.object(assistant, "_probe_first_model") as discover:
            assistant._chat_completion(self.cfg, self.messages, probe=True)
            assistant._chat_completion(self.cfg, self.messages)
            model_transport.request_turn(self.cfg, self.messages, tools=self.tools)
            discover.assert_not_called()
        self.assertEqual(self.payload(0), {"messages": self.messages, "max_tokens": 4096})
        self.assertEqual(self.payload(1), {"messages": self.messages})
        self.assertEqual(self.payload(2), {"messages": self.messages, "tools": self.tools, "tool_choice": "auto"})
        self.assertEqual(self.cfg["resolved_model"], "")
        for item in self.gateway.call_args_list:
            _, req, timeout = item.args
            self.assertEqual((req.method, req.full_url, timeout), ("POST", self.cfg["url"], 8))
            self.assertEqual(req.get_header("Authorization"), "Bearer synthetic-key")

    def test_deployment_discovery_cache_default_and_explicit_id(self):
        cfg = dict(self.cfg, managed=False, models_url="https://gateway.invalid/v1/models", reasoning=False)
        self.gateway.side_effect = [response('{"data":[{"id":"found"}]}')] + [
            message({"content": "正常"}, "stop") for _ in range(4)]
        with patch.dict(assistant._MODEL_PROBE_CACHE, clear=True):
            assistant._chat_completion(cfg, self.messages)
            model_transport.request_turn(cfg, self.messages, tools=self.tools)
            model_transport.request_turn(dict(cfg, models_url=""), self.messages)
            model_transport.request_turn(dict(cfg, model="selected"), self.messages)
        self.assertEqual(self.gateway.call_args_list[0].args[1].method, "GET")
        self.assertEqual([self.payload(i)["model"] for i in range(1, 5)],
                         ["found", "found", "default", "selected"])
        self.assertEqual(self.payload(1)["temperature"], 0.2)
        self.assertEqual(self.payload(2)["temperature"], 0.2)

    def test_native_reasoning_replayed_only_to_the_next_tool_request(self):
        body = {"content": "<think>隐藏</think>", "reasoning_content": " 中间字段 ", "tool_calls": [call("{}")]}
        self.gateway.side_effect = [message(body), message({"content": "完成", "reasoning_content": "末轮"}, "stop")]
        cfg = dict(self.cfg, model="selected")
        turn = model_transport.request_turn(cfg, self.messages, tools=self.tools)
        self.assertEqual(turn["content"], "")
        self.assertEqual(turn["reasoning_content"], " 中间字段 ")
        followup = self.messages + [
            {"role": "assistant", "content": "", "tool_calls": body["tool_calls"],
             "reasoning_content": turn["reasoning_content"]},
            {"role": "tool", "tool_call_id": "first", "content": "[]"},
        ]
        answer = model_transport.request_turn(cfg, followup, tools=self.tools)
        self.assertEqual(self.payload()["messages"], followup)
        self.assertEqual(self.payload()["model"], "selected")
        self.assertEqual(answer, {"content": "完成", "tool_calls": [], "finish": "stop"})
        self.assertNotIn("reasoning_content", read_turn(message(body)))

    def test_native_sse_preserves_trace_fragments_and_rejects_mixed_protocols(self):
        for mime in ("text/event-stream", "application/json"):
            with self.subTest(mime=mime):
                source = stream({"reasoning_content": "第一段 "}, {"reasoning_content": "第二段"},
                                {"tool_calls": [call("{")]}, {"tool_calls": [{"function": {"arguments": "}"}}]},
                                mime=mime)
                turn = read_turn(source, include_reasoning=True)
                self.assertEqual((turn["reasoning_content"], turn["content"]), ("第一段 第二段", ""))
                self.assertEqual(turn["tool_calls"][0]["arguments"], {})
        native, legacy = {"tool_calls": [call("{}")]}, {"function_call": call("{}")["function"]}
        for source in (message({**native, **legacy}), stream(native, legacy), stream(legacy, native)):
            with self.assertRaises(GatewayFailure) as exc:
                read_turn(source, include_reasoning=True)
            self.assertEqual(exc.exception.code, "invalid_response")

    def test_no_replay_for_plain_text_legacy_functions_or_reasoning_disabled(self):
        body = {"tool_calls": [call("{}")], "reasoning_content": "中间字段"}
        messages = self.messages + [{"role": "assistant", **body}]
        for cfg, tools in ((dict(self.cfg, reasoning=False), self.tools), (self.cfg, None)):
            self.gateway.return_value = message(body)
            turn = model_transport.request_turn(cfg, messages, tools=tools)
            self.assertNotIn("reasoning_content", turn)
            self.assertNotIn("reasoning_content", self.payload()["messages"][-1])
        self.gateway.return_value = message(body)
        with self.assertRaises(GatewayFailure) as exc:
            assistant._chat_completion(self.cfg, messages)
        self.assertEqual(exc.exception.code, "response")
        self.assertNotIn("reasoning_content", self.payload()["messages"][-1])
        self.assertEqual(messages[-1]["reasoning_content"], "中间字段")
        legacy = {"function_call": call("{}")["function"], "reasoning_content": "旧版"}
        for source in (message(legacy, "function_call"), stream(legacy, finish="function_call"),
                       message({"tool_calls": [call("{}")], "reasoning": "无关字段"})):
            self.assertNotIn("reasoning_content", read_turn(source, include_reasoning=True))

    def test_non_tool_messages_and_secret_echoes(self):
        messages = [{"role": role, "content": "正文", "reasoning_content": "无关字段"}
                    for role in ("system", "user", "assistant", "tool")]
        key = self.cfg["api_key"]
        self.gateway.side_effect = [message({"content": key, "reasoning_content": key, "tool_calls": [call("{}")]}),
                                    stream({"content": key}, finish="stop")]
        turn = model_transport.request_turn(self.cfg, messages, tools=self.tools)
        self.assertFalse(any("reasoning_content" in item for item in self.payload()["messages"]))
        self.assertEqual((turn["content"], turn["reasoning_content"]), ("[已脱敏]", "[已脱敏]"))
        self.assertEqual(assistant._chat_completion(self.cfg, self.messages), "[已脱敏]")

    def test_no_partial_tool_execution_on_bad_or_empty_responses(self):
        body = {"reasoning_content": "不可见"}
        invalid_trace = {"reasoning_content": "\ud800", "tool_calls": [call("{}")]}
        cases = [(message(body, "stop"), "reasoning_only"),
                 (stream(body, finish="stop"), "reasoning_only"),
                 (message({"content": ""}, "stop"), "empty_content"),
                 (message({**body, "refusal": "拒绝"}, "stop"), "refused"),
                 (stream({**body, "tool_calls": [call("{}")]}, finish="length"), "truncated"),
                 (stream({**body, "tool_calls": [call("{}")]}, finish=None, done=False), "incomplete"),
                 (response(json.dumps({"choices": [{"message": invalid_trace}]})), "invalid_response"),
                 (response('{"choices":[{"message":{"content":"OK"}}],"error":{"message":"不可见"}}'),
                  "gateway_error")]
        for source, code in cases:
            with self.subTest(code=code):
                self.gateway.return_value = source
                with self.assertRaises(GatewayFailure) as exc:
                    model_transport.request_turn(self.cfg, self.messages, tools=self.tools)
                self.assertEqual(exc.exception.code, code)
                self.assertNotIn("不可见", str(exc.exception))

    def test_deadline_limits_send_and_discards_late_result(self):
        with patch.object(model_transport, "time") as clock:
            clock.monotonic.return_value = 10
            with self.assertRaises(TimeoutError):
                model_transport.request_turn(self.cfg, self.messages, deadline=10)
            self.gateway.assert_not_called()
            clock.monotonic.side_effect = [10, 10.1, 13.1]
            self.gateway.return_value = message({"content": "超时"}, "stop")
            with self.assertRaises(TimeoutError):
                model_transport.request_turn(self.cfg, self.messages, deadline=13)
            self.assertEqual(self.gateway.call_args.args[2], 3)
