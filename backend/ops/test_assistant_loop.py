"""Model boundary regression tests. Script only the gateway and use real site records."""
import json
from urllib.error import HTTPError
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from . import assistant, assistant_settings, model_gateway
from .assistant_test_gateway import mock_gateway, native_call, site_answer
from .models import Milestone, Person, Project, ProjectNote, Todo


def call_json(tool, args):
    return {"action": "call_tools", "calls": [{"tool": tool, "args": args}]}


class AssistantLoopTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Person.objects.create(username="loop-user", role="member")
        cls.project = Project.objects.create(name="蓝雀演练", reporter=cls.user)
        cls.note = ProjectNote.objects.create(project=cls.project, author=cls.user, title="验证流程",
                                              content="先核对虚构的蓝雀演练表。")

    def setUp(self):
        self.client.force_login(self.user)
        self.history = []

    def ask(self, question, *, context=None):
        response = self.client.post("/api/assistant/ask", {
            "question": question, "history": self.history, "context": context or {},
        }, content_type="application/json", HTTP_ACCEPT="text/event-stream")
        self.assertEqual(response.status_code, 200)
        self.stream = b"".join(response.streaming_content).decode()
        frames = [json.loads(line[6:]) for line in self.stream.splitlines() if line.startswith("data: ")]
        self.assertIn("result", frames[-1])
        result = frames[-1]["result"]
        self.history.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": result["answer"],
                              **{k: result[k] for k in ("context_token", "chat_signature", "kind", "model_id")
                                 if k in result}}])
        return result

    def test_text_protocol_survives_multiple_queries(self):
        with mock_gateway([
            HTTPError("https://mock.invalid", 422, "tools unsupported", {}, None),
            call_json("search_notes", {"keyword": "验证流程"}),
            call_json("read_notes", {"ref_indices": [1]}),
            site_answer(self.note.content, 1, 2),
        ]) as turns:
            result = self.ask("这些资料里建议我先做哪一步？")
        self.assertEqual((result["mode"], result["agent"]["protocol"]), ("llm", "json_fallback"))
        self.assertEqual([t["tool"] for t in result["agent"]["tools_used"]], ["search_notes", "read_notes"])
        self.assertIn("tools", turns[0])
        self.assertEqual(len(turns), 4)
        for turn in turns[1:]:
            self.assertNotIn("tools", turn)
            self.assertIn("read_notes", turn["messages"][0]["content"])
            self.assertIn("ref_indices", turn["messages"][0]["content"])
        self.assertNotIn(self.note.content, str(turns[2]))
        self.assertIn(self.note.content, str(turns[3]))
        self.assertEqual(result["answer"], self.note.content)

    def test_malformed_arguments_never_become_unscoped_queries(self):
        for malformed in ([], "mine", None, False):
            with self.subTest(args=malformed), mock_gateway([
                call_json("query_tasks", malformed), {"action": "clarify", "question": "查哪个项目？"},
            ]) as turns:
                result = self.ask("能替我捋一下吗？")
                self.assertEqual(result["agent"]["tools_used"], [])
                self.assertIn("JSON 对象", str(turns[-1]))
                self.assertEqual(result["answer"], "查哪个项目？")

    def test_greeting_does_not_clear_selected_notes_and_rejection_is_not_streamed(self):
        refusal = "请提供文章原文，我无法查询站内记录。"
        with mock_gateway([
            native_call("search_notes"), "找到验证流程。", "你好。",
            {**native_call("read_notes", ref_indices=[1]), "content": refusal}, self.note.content,
        ]) as turns:
            self.ask("最近大家写了什么？")
            self.assertEqual(self.ask("你好")["kind"], "chat")
            result = self.ask("第一篇说了什么？")
        self.assertIn(self.note.title, turns[3]["messages"][0]["content"])
        self.assertEqual(result["answer"], self.note.content)
        self.assertIn(self.note.content, str(turns[-1]))
        self.assertNotIn(refusal, self.stream)

    def test_deleted_source_cannot_be_replayed_from_signed_history(self):
        with mock_gateway([native_call("search_notes"), site_answer("找到验证流程。"),
                           native_call("read_notes", ref_indices=[1]), site_answer(self.note.content),
                           {"action": "clarify", "question": "请重新选择文章。"}]) as turns:
            self.ask("找经验")
            self.ask("读第一篇")
            ProjectNote.objects.filter(pk=self.note.pk).update(deleted_at=timezone.now())
            self.ask("再压缩些")
        self.assertNotIn(self.note.content, str(turns[-1]))
        self.assertNotIn(self.note.title, str(turns[-1]))

    def test_no_business_facts_from_unresolved_objects_or_old_prose(self):
        with mock_gateway([native_call("read_notes", ref_indices=[1]),
                           site_answer("文章里说已经全部修复。")]):
            missing = self.ask("第一篇讲什么？")
        self.assertNotIn("已经全部修复", self.stream)
        self.assertIn("请先搜索", missing["answer"])
        self.assertFalse(missing["agent"]["analyzed"])

    def test_explicit_legacy_search_parameters_survive_a_short_follow_up(self):
        ProjectNote.objects.create(project=self.project, author=self.user, title="不相关的项目")
        for alias in ("search_notes", "notes"):
            with self.subTest(alias=alias), mock_gateway([{"tool": alias, "keyword": "验证流程", "period": "week"}]):
                answer = self.ask("还有吗？")
                self.assertIn("验证流程", answer["answer"])
                self.assertNotIn("不相关的项目", answer["answer"])

    def test_earlier_project_cannot_disappear_mid_turn(self):
        other = Project.objects.create(name="另一项目", reporter=self.user)
        def reply(payload):
            if payload["messages"][-1]["role"] == "user":
                return native_call("get_project_brief", project_name=self.project.name)
            Project.objects.filter(pk=self.project.pk).update(deleted_at=timezone.now())
            return native_call("get_project_brief", project_name=other.name)
        with mock_gateway(reply) as turns:
            result = self.ask("对比演练项目与另一项目")
        self.assertEqual(len(turns), 2)
        self.assertEqual(result["citations"], [])
        self.assertIn("有变化", result["answer"])
        self.assertNotIn(self.project.name, self.stream)

    def test_invalid_model_count_must_not_be_streamed_as_a_fact(self):
        with mock_gateway([
            {**native_call("query_tasks", scope="invalid"), "content": "你有 999 项待办。"},
            native_call("query_tasks", scope="mine"), "没有待办。",
        ]) as turns:
            result = self.ask("手上还有多少活？")
        self.assertEqual(len(turns), 3)
        self.assertEqual(result["agent"]["tools_used"][0]["count"], 0)
        self.assertNotIn("999", self.stream)
        stats = json.loads(turns[-1]["messages"][-1]["content"])["stats"]
        self.assertEqual(stats["by_status"]["overdue"], 0)

    def test_list_and_detail_same_turn_keep_scope_for_next_filter(self):
        other = Project.objects.create(name="另一项目", reporter=self.user)
        peer = Person.objects.create(username="loop-peer")
        stage = Milestone.objects.create(project=self.project, title="核对")
        elsewhere = Milestone.objects.create(project=other, title="复查")
        for milestone, owner, title in ((stage, self.user, "蓝雀验收"), (stage, peer, "别人的核对"),
                                        (elsewhere, self.user, "另一项目巡检")):
            Todo.objects.create(milestone=milestone, assignee=owner, title=title, block_reason="待复核")
        with mock_gateway([
            native_call("query_tasks", project_name=self.project.name, scope="mine", kind="todo"),
            native_call("get_task_detail", ref_index=1), site_answer("蓝雀验收待复核。", 1, 2),
            native_call("query_tasks", status="blocked"), site_answer("蓝雀验收待复核。"),
        ]) as turns:
            first = self.ask("查我在蓝雀演练的普通待办，再看第一项详情")
            self.assertEqual([item["tool"] for item in first["agent"]["tools_used"]],
                             ["query_tasks", "get_task_detail"])
            self.assertTrue(first["context_token"])
            result = self.ask("只看阻塞的", context={"project_id": other.pk, "route": f"/projects/{other.pk}"})
        step = result["agent"]["tools_used"][0]
        self.assertEqual((step["status"], step["scope"], step["count"]), ("ok", "本人 · 蓝雀演练", 1))
        evidence = json.loads(turns[-1]["messages"][-1]["content"])
        self.assertEqual(evidence["stats"]["kind_filter"], "todo")
        self.assertIn("蓝雀验收", evidence["facts"])
        self.assertNotIn("别人的核对", evidence["facts"])
        self.assertNotIn("另一项目巡检", evidence["facts"])

    def test_multiple_task_lists_and_detail_still_require_a_target(self):
        other = Project.objects.create(name="另一项目", reporter=self.user)
        for project in (self.project, other):
            stage = Milestone.objects.create(project=project, title="复查")
            Todo.objects.create(milestone=stage, assignee=self.user, title=project.name + "任务", block_reason="待复核")
        with mock_gateway([
            native_call("query_tasks", project_name=self.project.name),
            native_call("query_tasks", project_name=other.name),
            native_call("get_task_detail", ref_index=1), site_answer("已对比项目待办。", 1, 2, 3),
            native_call("query_tasks", status="blocked"), {"action": "clarify", "question": "请指定项目。"},
        ]):
            first = self.ask("对比蓝雀演练和另一项目的待办，并查看后者第一项详情")
            self.assertEqual([item["status"] for item in first["agent"]["tools_used"]], ["ok", "ok", "ok"])
            with patch("ops.assistant_workload.items_for") as read:
                result = self.ask("只看阻塞的")
                self.assertEqual(result["agent"]["tools_used"][0]["status"], "ambiguous")
                self.assertEqual(result["citations"], [])
                read.assert_not_called()

    def test_sources_are_result_numbers_not_claims_or_page_indices(self):
        for refs in ([], [0], [2], [True], [1, 1], ["1"], "1", None):
            reply = {"action": "answer", "sources": refs, "answer": "逾期 3 项"}
            with self.subTest(refs=refs), mock_gateway([native_call("query_tasks", scope="mine"), reply]):
                result = self.ask("我的待办呢？")
                self.assertEqual(result["mode"], "offline")
                self.assertNotIn("逾期 3 项", self.stream)
                self.assertTrue(result["reference"])

    def test_zero_in_plain_chinese_and_formatted_markdown_are_not_rejected(self):
        body = "**没有逾期**，也无逾期的事件整改。\n\n- 当前无需跟进"
        with mock_gateway([native_call("query_tasks", scope="mine"), site_answer(body)]) as turns:
            result = self.ask("我今天主要要关注哪些任务")
        self.assertEqual((result["mode"], result["answer"]), ("llm", body))
        self.assertEqual(json.loads(turns[-1]["messages"][-1]["content"])["source"], 1)
        self.assertFalse(result["fallback_notice"])

    def test_legacy_invalid_sources_never_render_or_trigger_format_retries(self):
        for first in (site_answer("你已超负荷工作 999 个小时。", 0), '{"action":"answer","answer":"未闭合'):
            with self.subTest(first=first), mock_gateway([native_call("query_tasks", scope="mine"), first]) as turns:
                result = self.ask("今天还有待办吗？")
                self.assertEqual(len(turns), 2)
                self.assertEqual(len(result["agent"]["tools_used"]), 1)
                self.assertEqual(result["mode"], "offline")
                self.assertNotIn("999", self.stream)
                self.assertNotIn("未闭合", self.stream)
                self.assertTrue(result["reference"])
        with mock_gateway([native_call("get_ops_report", report_type="remediation"),
                           site_answer("有 99 项整改", 99)]) as turns:
            result = self.ask("逾期的整改呢？")
        self.assertEqual(len(turns), 2)
        self.assertEqual(result["mode"], "offline")
        self.assertNotIn("有 99 项整改", self.stream)
        self.assertTrue(result["reference"])

    def mode(self, mode, recommended=None, *, reasoning=False):
        cfg = {"managed": True, "url": "https://mock.invalid/chat/completions", "model_label": "虚构模型",
               "model": "", "model_id": "mock", "revision": assistant_settings.snapshot()[1],
               "tool_mode": mode, "reasoning": reasoning}
        if recommended:
            cfg["capabilities"] = {"recommended": recommended}
        return patch.object(assistant, "llm_config", return_value=cfg)

    def test_plain_markdown_after_lookup_never_requests_a_wrapper(self):
        fence = chr(96) * 3
        for text in ("## 验证结果\n\n- **没有逾期**\n- 无事件整改",
                     fence + 'json\n{"项目":"演练"}\n' + fence, '{"项目":"演练"}',
                     "### 今日简报\n" + "演练记录。\n" * 410):
            with self.subTest(size=len(text)), mock_gateway([native_call("query_tasks", scope="mine"), text]) as turns:
                result = self.ask("今天有哪些任务？")
                self.assertEqual(len(turns), 2)
                self.assertEqual((result["kind"], result["mode"], result["answer"]), ("site", "llm", text.strip()))
                self.assertTrue(result["citations"])
                self.assertNotIn("最终响应格式", str(turns))
                self.assertNotIn('"action":"answer"', turns[-1]["messages"][0]["content"])
                self.assertFalse(result["fallback_notice"])

    def test_saved_and_manual_modes_preserve_blank_upstream_model_and_chat(self):
        for mode, rec, protocol in (("native", "text", "native_tools"), ("auto", "native", "native_tools"),
                                    ("auto", "compat", "json_fallback"), ("compat", "native", "json_fallback")):
            native = protocol == "native_tools"
            call = native_call("search_notes") if native else call_json("search_notes", {})
            self.history = []
            with self.subTest(mode=mode, recommended=rec), self.mode(mode, rec), mock_gateway([
                "你好！", call, "**找到了验证流程。**",
            ], config=False) as turns:
                self.assertEqual(self.ask("你好")["kind"], "chat")
                result = self.ask("查经验")
                self.assertEqual(len(turns), 3)
                self.assertEqual(result["agent"]["protocol"], protocol)
                self.assertEqual(result["answer"], "**找到了验证流程。**")
                self.assertTrue(result["citations"])
                self.assertIn("你好！", str(turns[1]))
                self.assertNotIn("你好！", str(turns[2]))
                for turn in turns:
                    self.assertNotIn("model", turn)
                    self.assertEqual("tools" in turn, native)
                    self.assertEqual("tool_choice" in turn, native)

    def test_text_only_ignores_tool_instructions_and_does_not_receive_site_data(self):
        with self.mode("native"), mock_gateway([native_call("search_notes"), "找到了一篇。"], config=False):
            self.ask("查经验演练标题")
        with self.mode("auto", "text"), mock_gateway([
            "请补充材料。", "## 建议\n- 复核", native_call("search_notes"),
        ], config=False) as turns:
            unavailable = self.ask("读第一篇", context={"list_ref_index": 1, "note_id": self.note.pk})
            self.assertIn("纯文本", unavailable["answer"])
            self.assertFalse(turns)
            self.history = self.history[:-2]
            result = self.ask("读第一篇")
            self.assertEqual(result["kind"], "chat")
            self.assertEqual(result["agent"]["protocol"], "text")
            self.assertFalse(result["citations"])
            self.assertEqual(self.ask("帮我润色")["answer"], "## 建议\n- 复核")
            self.assertIn("请补充材料", str(turns[1]))
            failed = self.ask("最近有哪些经验？")
            self.assertEqual(failed["mode"], "offline")
            self.assertFalse(failed["citations"])
        self.assertEqual(len(turns), 3)
        self.assertFalse(any("tools" in turn for turn in turns))
        self.assertNotIn(self.note.title, str(turns))
        self.assertNotIn(self.note.content, str(turns))
        self.assertNotIn("查经验演练标题", str(turns))

    def test_only_explicit_tool_incompatibility_can_fall_back(self):
        from io import BytesIO
        status, _ = model_gateway._classify_http_error(400, BytesIO(
            b'{"error":{"param":"tools","code":"unsupported_parameter"}}'))
        self.assertEqual(status, "unsupported_tools")
        exc = HTTPError("https://mock.invalid", 400, "gateway", {}, None)
        exc.gateway_code = status
        with self.mode("auto"), mock_gateway([exc, call_json("search_notes", {}), "有验证流程。"], config=False) as turns:
            result = self.ask("找经验")
            self.assertEqual(result["agent"]["protocol"], "json_fallback")
            self.assertEqual(len(turns), 3)
            self.assertNotIn("tools", turns[1])
        for mode, err in (("auto", HTTPError("https://mock.invalid", 400, "invalid model", {}, None)),
                          ("native", exc), ("compat", exc)):
            with self.mode(mode), mock_gateway([err], config=False) as turns:
                failed = self.ask("你好")
                self.assertEqual(failed["mode"], "offline")
                if err is exc:
                    self.assertIn("工具参数", failed["failure_detail"])
                self.assertEqual(len(turns), 1)

    def test_deployment_gateway_rejects_tools_in_error_body(self):
        from io import BytesIO
        cfg = {"managed": False, "model": "gateway", "model_id": "deployment",
               "url": "https://mock.invalid/chat/completions", "revision": assistant_settings.snapshot()[1]}
        error = HTTPError(cfg["url"], 400, "Bad Request", {}, BytesIO(
            b'{"error":{"param":"tools","code":"unsupported_parameter"}}'))
        reply = BytesIO(json.dumps({"choices": [{"message": {"content": "你好！"}, "finish_reason": "stop"}]}).encode())
        reply.status, reply.headers = 200, {"Content-Type": "application/json"}
        with patch.object(assistant, "llm_config", return_value=cfg), patch.object(assistant, "build_opener") as opener:
            opener.return_value.open.side_effect = [error, reply]
            result = self.ask("你好")
            self.assertEqual(result["answer"], "你好！")
            requests = [json.loads(c.args[0].data) for c in opener.return_value.open.call_args_list]
            self.assertEqual(["tools" in req for req in requests], [True, False])

    def test_native_thinking_replayed_only_in_same_tool_turn(self):
        secret = "private-thinking-marker"
        with self.mode("native", reasoning=True), mock_gateway([
            {**native_call("search_notes"), "reasoning_content": secret},
            "找到了验证流程。", "你好！",
        ], config=False) as turns:
            self.ask("查经验")
            self.assertNotIn(secret, self.stream)
            self.assertEqual(turns[1]["messages"][-2]["reasoning_content"], secret)
            self.ask("你好")
            self.assertNotIn(secret, str(turns[2]))

    def test_bound_list_click_reads_one_record_in_one_model_request(self):
        with mock_gateway([native_call("search_notes"), "查到了一篇。", self.note.content]) as turns:
            self.ask("查经验")
            reply = self.ask("阅读原文", context={"list_ref_index": 1, "note_id": self.note.pk})
        self.assertEqual(len(turns), 3)
        self.assertNotIn("tools", turns[-1])
        self.assertIn(self.note.content, str(turns[-1]))
        self.assertEqual(reply["answer"], self.note.content)
        self.assertEqual(reply["citations"][0]["title"], self.note.title)

    def test_duplicate_calls_terminate_with_first_verified_result(self):
        with mock_gateway([native_call("search_notes"), native_call("search_notes")]) as turns:
            result = self.ask("最近有什么分享？")
        self.assertEqual(len(turns), 2)
        self.assertEqual(len(result["agent"]["tools_used"]), 1)
        self.assertIn(self.note.title, result["answer"])
        self.assertFalse(result["agent"]["analyzed"])

    def test_scope_is_sanitized_in_trace_and_gateway(self):
        address = "example@example.invalid"
        project = Project.objects.create(name=address, reporter=self.user)
        with mock_gateway([native_call("get_project_brief", use_current_project=True), site_answer("请核对项目进展。")]) as turns:
            result = self.ask("帮我过一下手头这个", context={"project_id": project.pk})
        self.assertNotIn(address, str(turns))
        self.assertNotIn(address, str(result["agent"]))

    def test_closing_stream_during_first_stage_makes_no_gateway_request(self):
        with mock_gateway([]) as calls:
            response = self.client.post("/api/assistant/ask", {"question": "看看我的任务"},
                                        content_type="application/json", HTTP_ACCEPT="text/event-stream")
            self.assertIn(b"event: stage", next(iter(response.streaming_content)))
            # Close the streaming iterator, keeping Django’s test-transaction cleanup in place.
            response._iterator.close()
        self.assertEqual(calls, [])
