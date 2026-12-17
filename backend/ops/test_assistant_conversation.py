"""Browser-shaped multi-turn requests. Only the model gateway is scripted."""
import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .assistant_test_gateway import chat_answer, mock_gateway, native_call, site_answer
from .models import Meeting, Milestone, Person, Project, ProjectNote, Report, Todo, WorkHistory, WritingPolicy


class AssistantConversationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Person.objects.create(username="conversation_user", first_name="演练成员", role="member")
        cls.other = Person.objects.create(username="conversation_peer", first_name="外组成员", role="member")
        cls.first = Project.objects.create(name="网关演练", reporter=cls.user)
        cls.second = Project.objects.create(name="存储复核", reporter=cls.other)

    def setUp(self):
        self.client.force_login(self.user)
        self.history = []
        self.stream = False

    def ask(self, question, *, context=None, history=None, summary_action=None, brief_scene=None, model_id=""):
        payload = {"question": question, "model_id": model_id, "context": context or {"route": "/workbench"},
                   "history": self.history[-10:] if history is None else history}
        if summary_action:
            payload["summary_action"] = summary_action
        if brief_scene:
            payload["brief_scene"] = brief_scene
        response = self.client.post("/api/assistant/ask", payload, content_type="application/json",
                                    HTTP_ACCEPT="text/event-stream" if self.stream else "application/json")
        self.assertEqual(response.status_code, 200, question)
        if self.stream:
            self.assertTrue(response.streaming)
            events = []
            for frame in b"".join(response.streaming_content).decode().strip().split("\n\n"):
                name, data = frame.split("\n", 1)
                events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
            self.assertEqual(events[-1][0], "done", events)
            result = events[-1][1]["result"]
            self.assertEqual(events[-1][1]["answer"], result["answer"])
            self.assertEqual("".join(data["text"] for name, data in events if name == "delta"), result["answer"])
        else:
            result = response.json()
        self.history.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": result["answer"],
                              **{k: result[k] for k in ("kind", "model_id", "context_token", "chat_signature")
                                 if k in result}}])
        return result

    def tool_turn(self, question, call, answer, *, status="ok"):
        with mock_gateway([call, site_answer(answer)]) as requests:
            result = self.ask(question)
        self.assertEqual((result["mode"], result["answer"]), ("llm", answer))
        self.assertTrue(result["context_token"])
        self.assertTrue(result["chat_signature"])
        self.assertEqual(len(requests), 2)
        self.generation = requests[-1]["messages"]
        message = self.generation[-1]
        self.assertEqual(message["role"], "tool")
        evidence = json.loads(message["content"])
        self.assertEqual(evidence["tool"], call["tool_calls"][0]["function"]["name"])
        self.assertEqual(evidence["status"], status)
        return result, requests[0]["messages"], evidence

    def test_summary_buttons_reload_latest_and_skip_planning(self):
        self.stream = True
        today = timezone.localdate()
        stage = Milestone.objects.create(project=self.first, title="验证")
        done = Todo.objects.create(milestone=stage, assignee=self.user, title="复测", end_date=today,
                                   status="done", completed_at=timezone.now(), work_notes={"outcome": "初次通过"})
        pending = Todo.objects.create(milestone=stage, assignee=self.user, title="等待窗口", end_date=today)
        with mock_gateway([native_call("get_personal_work_summary_material", date_range="today"),
                           "初次通过，等待窗口。", "**二次通过**", "复测通过。", "等待窗口。"]) as turns:
            first = self.ask("今天的工作总结")
            self.assertEqual(first["agent"]["summary_actions"], ["shorten", "done"])
            self.assertIn("初次通过", str(turns[-1]))
            done.work_notes = {"outcome": "二次通过"}
            done.save(update_fields=["work_notes"])
            second = self.ask(first["suggestions"][1], context={"route": "/knowledge"}, summary_action="done")
            self.assertEqual(len(turns), 3)
            self.assertEqual(second["agent"]["summary_actions"], ["shorten", "pending"])
            self.assertEqual(second["answer"], "**二次通过**")
            self.assertTrue(second["context_token"])
            self.assertTrue(second["citations"])
            self.assertIn("二次通过", str(turns[-1]))
            self.assertNotIn("初次通过", str(turns[-1]))
            self.assertNotIn(pending.title, str(turns[-1]))
            third = self.ask(second["suggestions"][0], summary_action="shorten")
            self.assertIn("二次通过", str(turns[-1]))
            self.assertNotIn(pending.title, str(turns[-1]))
            self.ask(third["suggestions"][1], summary_action="pending")
            self.assertIn(pending.title, str(turns[-1]))
            self.assertNotIn("二次通过", str(turns[-1]))
            self.assertEqual(len(turns), 5)
            self.assertFalse(any("tools" in t for t in turns[2:]))
        with mock_gateway([]):
            response = self.client.post("/api/assistant/ask", {"question": "只看未完成", "summary_action": "pending"},
                                        content_type="application/json")
            self.assertEqual(response.status_code, 409)

    def test_unverified_text_has_no_sources_and_is_excluded_from_new_evidence(self):
        with mock_gateway(["你有 999 项。", native_call("query_tasks", scope="mine"), "没有待办。"]) as turns:
            reply = self.ask("我有哪些待办？")
            self.assertEqual(reply["kind"], "chat")
            self.assertFalse(reply["citations"])
            self.assertNotIn("context_token", reply)
            self.assertEqual(len(turns), 1)
            self.ask("请查一下实际情况")
            self.assertNotIn("999", str(turns[-1]["messages"]))
            self.assertEqual(len(turns), 3)

    def test_same_owner_different_dates_keep_both_sources_when_comparing(self):
        today = timezone.localdate()
        stage = Milestone.objects.create(project=self.first, title="验证")
        for title, due in [("昨天的演练", today - timedelta(days=1)), ("今天的复查", today)]:
            Todo.objects.create(milestone=stage, assignee=self.user, title=title, end_date=due)
        with mock_gateway([native_call("query_tasks", scope="mine", period="yesterday", date_by="due"),
                           native_call("query_tasks", scope="mine", period="today", date_by="due"),
                           "昨天演练，今天复查。"]):
            result = self.ask("对比我昨天和今天到期的任务")
        for title in ("昨天的演练", "今天的复查"):
            self.assertIn(title, str(result["citations"]))

    def test_refined_scope_also_applies_to_fallback_and_final_model_context(self):
        stage = Milestone.objects.create(project=self.first, title="验证")
        Todo.objects.create(milestone=stage, assignee=self.user, title="未完成的验证", end_date=timezone.localdate())
        Todo.objects.create(milestone=stage, assignee=self.user, title="已确认的配置", status="done",
                            completed_at=timezone.now(), end_date=timezone.localdate())
        for last_reply in [TimeoutError(), "已确认的配置"]:
            with self.subTest(reply=last_reply), mock_gateway([
                native_call("query_tasks", scope="mine"), native_call("query_tasks", status="done"), last_reply,
            ]) as turns:
                self.history.clear()
                result = self.ask("我的任务，只看已完成的")
                self.assertIn("未完成的验证", str(turns[1]["messages"]))
                self.assertNotIn("未完成的验证", str(turns[-1]["messages"]))
                self.assertNotIn("未完成的验证", str(result["citations"]))
                self.assertNotIn("未完成的验证", result["answer"])
                self.assertIn("已确认的配置", result["answer"])
                self.assertEqual(result["mode"], "offline" if isinstance(last_reply, Exception) else "llm")

    def test_comparison_keeps_totals_across_steps_and_legacy_analyze_applies_next_filter(self):
        stage = Milestone.objects.create(project=self.first, title="验证")
        Todo.objects.create(milestone=stage, assignee=self.user, title="等待上游", end_date=timezone.localdate())
        Todo.objects.create(milestone=stage, assignee=self.user, title="复核完毕", status="done",
                            completed_at=timezone.now(), end_date=timezone.localdate())
        with mock_gateway([native_call("query_tasks", scope="mine"),
                           native_call("query_tasks", status="done", compare_with_previous=True),
                           "完成 1/2 项。"]) as turns:
            report = self.ask("我的任务一共有多少，完成了多少，完成率呢？")
            rows = [json.loads(m["content"]) for m in turns[-1]["messages"] if m["role"] == "tool"]
            self.assertEqual([r["count"] for r in rows], [2, 1])
            self.assertIn("等待上游", str(report["citations"]))
        with mock_gateway([{"tool": "analyze"}, "2 项中完成了 1 项。"]) as turns:
            replay = self.ask("换种方式说明完成率")
            self.assertEqual([(r["status"], r["count"]) for r in replay["agent"]["tools_used"]],
                             [("ok", 2), ("ok", 1)])
            self.assertEqual(len(turns), 2)
        for final in ("复核完毕", TimeoutError()):
            self.history.clear()
            with self.subTest(final=final), mock_gateway([native_call("query_tasks", scope="mine"), "有两项。",
                               {"tool": "analyze"}, native_call("query_tasks", status="done"), final]) as turns:
                self.ask("我的任务")
                result = self.ask("继续分析，只看已完成。")
                self.assertIn("等待上游", str(turns[-2]["messages"]))
                self.assertNotIn("等待上游", str(turns[-1]["messages"]))
                self.assertNotIn("等待上游", str(result["citations"]))
                self.assertNotIn("等待上游", result["answer"])
                self.assertIn("复核完毕", result["answer"])

    def brief_pages(self):
        today = timezone.localdate()
        stage = Milestone.objects.create(project=self.first, title="演练准备", start_date=today, end_date=today)
        self.brief_task = Todo.objects.create(milestone=stage, assignee=self.user, title="主备路径复核",
                                              status="doing", block_reason="等待演练窗口", end_date=today)
        self.meeting = Meeting.objects.create(host=self.user, title="蓝雀专项周会", kind="week",
                                              start_date=today, end_date=today,
                                              agenda=[{"project_id": self.first.pk, "minutes": 5}])
        self.meeting.attendees.add(self.user)
        pages = {
            "workbench": ({"route": "/workbench"}, "生成今日简报，梳理今天的重点待办和项目风险"),
            "analytics": ({"route": "/projects"}, "分析在办项目的主要风险和需要关注的事项"),
            "project": ({"route": f"/projects/{self.first.pk}", "project_id": self.first.pk},
                        "总结这个项目的进展、风险和下一步安排"),
            "agenda": ({"route": f"/meetings/{self.meeting.pk}", "meeting_id": self.meeting.pk},
                       "整理本场会议的议程重点和风险"),
        }
        WritingPolicy.objects.create(pk=1, enabled_scenes=list(pages))
        return pages

    def test_four_explicit_briefs_use_one_call_each_and_no_cross_page_prose(self):
        pages = self.brief_pages()
        self.stream = True
        for scene, (context, question) in pages.items():
            answer = f"**本轮简报 {scene}**"
            with self.subTest(scene=scene), mock_gateway([answer]) as turns:
                result = self.ask(question, context=context, brief_scene=scene)
                self.assertEqual(len(turns), 1)
                self.assertNotIn("tools", turns[0])
                self.assertEqual(len(turns[0]["messages"]), 2)
                self.assertNotIn("本轮简报", str(turns))
                self.assertNotIn("/projects/", str(turns))
                self.assertEqual(result["kind"], "site")
                self.assertEqual(result["mode"], "llm")
                self.assertEqual(result["agent"]["tool"], "get_page_brief")
                self.assertFalse(result["agent"]["planned"])
                self.assertIn(answer, result["answer"])
                self.assertTrue(result["citations"])
                self.assertTrue(result["context_token"])
                self.assertTrue(result["chat_signature"])

    def test_project_brief_followup_after_navigation_rereads_original_project(self):
        ctx, q = self.brief_pages()["project"]
        new_page = {"route": f"/projects/{self.second.pk}", "project_id": self.second.pk}
        with mock_gateway(["第一轮独立答复", native_call("get_page_brief", scene="project", use_previous=True),
                           "复核已改期。"]) as turns:
            self.ask(q, context=ctx, brief_scene="project")
            self.brief_task.block_reason = "等待机房复核"
            self.brief_task.save()
            result = self.ask("简短些，还卡在哪里？", context=new_page)
            self.assertEqual(len(turns), 3)
            self.assertIn("get_page_brief(scene=project, use_previous=true)", str(turns[1]["messages"]))
            self.assertNotIn("第一轮独立答复", str(turns[1:]))
            self.assertIn("等待机房复核", str(turns[2]))
            self.assertNotIn("等待演练窗口", str(turns[2]))
            self.assertNotIn(self.second.name, str(turns[2]))
            self.assertTrue(any(c["route"].startswith(ctx["route"]) for c in result["citations"]))

    def test_project_followup_rejects_extra_current_page_lookup_before_read_and_send(self):
        ctx, q = self.brief_pages()["project"]
        new = {"route": f"/projects/{self.second.pk}", "project_id": self.second.pk}
        stage = Milestone.objects.create(project=self.second, title="不相关阶段")
        Todo.objects.create(milestone=stage, assignee=self.other, title="不相关任务", block_reason="等盘点单")
        wrong = native_call("query_tasks", scope="project", status="blocked", use_current_project=True)
        batch = native_call("get_page_brief", scene="project", use_previous=True)
        batch["tool_calls"].append({**wrong["tool_calls"][0], "id": "call_2"})
        self.stream = True
        with mock_gateway(["首轮", wrong, "精简后", batch, "等新清单", wrong, "已切到新项目"]) as calls:
            self.ask(q, context=ctx, brief_scene="project")
            brief = self.ask("精简一下", context=new)
            self.brief_task.block_reason = "等新清单"
            self.brief_task.save()
            blocked = self.ask("只说刚才项目的阻塞原因", context=new)
            for result, sent in ((brief, calls[2]), (blocked, calls[4])):
                self.assertEqual([t["scope"] for t in result["agent"]["tools_used"]], [self.first.name])
                self.assertTrue(all(c["route"].split("?")[0] == ctx["route"] for c in result["citations"]))
                self.assertNotIn("等盘点单", str(sent))
                self.assertNotIn(self.second.name, str(sent))
                self.assertNotIn("tools", sent)
            self.assertIn("等新清单", str(calls[4]))
            self.assertNotIn("等待演练窗口", str(calls[4]))
            switched = self.ask("换成当前项目，只说阻塞原因", context=new)
            self.assertEqual(switched["agent"]["scope"], self.second.name)
            self.assertIn("等盘点单", str(calls[-1]))

    def test_pre_meeting_followup_reuses_report_instead_of_new_meeting_minutes(self):
        ctx, q = self.brief_pages()["agenda"]
        today = timezone.localdate()
        Report.objects.create(project=self.first, kind="week", start_date=today, end_date=today,
                              progress="封签已抽检", plans="计划周五复核", submitted=True)
        another = Meeting.objects.create(host=self.user, title="别场讨论会", kind="month",
                                         start_date=today, end_date=today)
        new = {"route": f"/meetings/{another.pk}", "meeting_id": another.pk}
        wrong = native_call("get_meeting_detail", use_current_meeting=True)
        with mock_gateway(["原会议概览", wrong, "已抽检，待复核。", wrong, "当前会议议程"]) as calls:
            self.ask(q, context=ctx, brief_scene="agenda")
            result = self.ask("刚才那场会，哪些已经完成，哪些还只是计划？", context=new)
            self.assertEqual(result["agent"]["tool"], "get_page_brief")
            self.assertEqual(result["agent"]["scope"], self.meeting.title)
            self.assertEqual(result["mode"], "llm")
            self.assertNotIn("追问该纪要", str(calls[1]))
            self.assertNotIn(another.title, str(calls))
            self.assertIn("封签已抽检", str(calls[2]))
            self.assertIn("计划周五复核", str(calls[2]))
            self.assertTrue(all(c["route"].split("?")[0] == ctx["route"] for c in result["citations"]))
            current = self.ask("现在这场会议的议程呢？", context=new)
            self.assertEqual(current["agent"]["scope"], another.title)

    def test_prior_brief_followup_keeps_scene_switch_and_missing_object_guards(self):
        ctx, q = self.brief_pages()["project"]
        new = {"route": f"/projects/{self.second.pk}", "project_id": self.second.pk}
        wrong = {"action": "call_tools", "calls": [{"tool": "get_page_brief", "args": {"scene": "project"}}]}
        with mock_gateway(["首次查询", wrong, wrong]) as calls:
            self.ask(q, context=ctx, brief_scene="project")
            WritingPolicy.objects.filter(pk=1).update(enabled_scenes=[])
            disabled = self.ask("刚才那个项目卡在哪里？", context=new)
            self.assertEqual(disabled["mode"], "offline")
            self.assertIn("等待演练窗口", disabled["answer"])
            self.assertNotIn("等待演练窗口", str(calls[1:]))
            WritingPolicy.objects.filter(pk=1).update(enabled_scenes=["project"])
            Project.objects.filter(pk=self.first.pk).update(deleted_at=timezone.now())
            missing = self.ask("刚才项目有什么风险？", context=new)
            self.assertFalse(missing["citations"])
            self.assertNotIn(self.second.name, missing["answer"])
            self.assertEqual(len(calls), 3)

    def test_exhausted_tool_steps_explain_why_only_records_remain(self):
        with mock_gateway([native_call("query_tasks", scope="mine", status=status)
                           for status in ("pending", "overdue", "blocked", "done")]) as calls:
            result = self.ask("看看我的各类待办")
        self.assertEqual(len(calls), 4)
        self.assertEqual(result["mode"], "offline")
        self.assertIn("上限", result["fallback_notice"])
        self.assertFalse(result["agent"]["analyzed"])

    def test_shortening_a_new_chat_does_not_reopen_an_older_brief(self):
        ctx, q = self.brief_pages()["project"]
        with mock_gateway(["项目简报", "祝你生日快乐，万事顺心。", "生日快乐！", "需要解释哪一句？"]) as calls:
            self.ask(q, context=ctx, brief_scene="project")
            self.ask("帮我写一句生日祝福")
            result = self.ask("精简一下")
            self.assertEqual((result["kind"], result["answer"]), ("chat", "生日快乐！"))
            self.assertEqual(len(calls), 3)
            self.ask("？", history=self.history[:2])
            self.assertEqual(len(calls), 4)
            self.assertNotIn("等待演练窗口", str(calls[1:]))

    def test_brief_synthesis_never_displays_a_serialized_tool_request(self):
        ctx, q = self.brief_pages()["project"]
        marker = '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="get_page_brief">\n</｜｜DSML｜｜ calls>'
        with mock_gateway(["第一次回答", native_call("get_page_brief", scene="project", use_previous=True),
                           marker]) as calls:
            self.ask(q, context=ctx, brief_scene="project")
            result = self.ask("精简一下")
        self.assertEqual(result["mode"], "offline")
        self.assertNotIn("DSML", result["answer"])
        self.assertIn("等待演练窗口", result["answer"])
        self.assertTrue(result["fallback_notice"])
        self.assertEqual(len(calls), 3)
        self.assertNotIn("需要查数时直接调用工具", calls[-1]["messages"][0]["content"])
        self.assertNotIn("tools", calls[-1])

    def test_prior_meeting_with_two_categories_ignores_new_filters_and_unverified_answer(self):
        ctx, q = self.brief_pages()["agenda"]
        page = {"route": "/todos", "todo_filters": {"project_id": self.second.pk}}
        with mock_gateway(["会前看点", "已全部完成", "主备路径复核仍受阻。"]) as calls:
            self.ask(q, context=ctx, brief_scene="agenda")
            reply = self.ask("上一场会，分别说说已完成和计划", context=page)
            self.assertEqual(reply["answer"], "主备路径复核仍受阻。")
            self.assertNotIn("待办筛选=", str(calls[1:]))
            self.assertNotIn("已全部完成", str(calls[2]))
            self.assertIn("等待演练窗口", str(calls[2]))
            self.assertEqual(reply["agent"]["scope"], self.meeting.title)

    def test_local_followup_and_explicit_switch_with_previous_project_mentioned(self):
        ctx, q = self.brief_pages()["project"]
        new = {"route": f"/projects/{self.second.pk}", "project_id": self.second.pk}
        self.second.risk = "本次特定风险"
        self.second.save()
        current = native_call("get_page_brief", scene="project")
        with mock_gateway([current, "仅新项目", current, "按原格式说明新项目"]) as calls:
            self.ask(q, context=ctx, brief_scene="project", model_id="local")
            prior = self.ask("只列刚才项目的两个阻塞原因", context=new, model_id="local")
            self.assertIn("等待演练窗口", prior["answer"])
            self.assertNotIn(self.second.name, prior["answer"])
            self.assertFalse(calls)
            switched = self.ask("刚才项目先不看了，换成存储复核", context=new)
            self.assertEqual(switched["agent"]["scope"], self.second.name)
            self.assertIn("本次特定风险", str(calls[-1]))
            formatted = self.ask("按刚才项目的格式总结存储复核", context=new, history=self.history[:2])
            self.assertEqual(formatted["agent"]["scope"], self.second.name)
            self.assertNotIn("等待演练窗口", str(calls))

    def test_brief_does_not_send_disabled_scenes_or_wrong_objects_to_gateway(self):
        pages = self.brief_pages()
        ctx, q = pages["project"]
        with mock_gateway([]) as calls:
            for scene, (context, question) in pages.items():
                offline = self.ask(question, context=context, brief_scene=scene, model_id="local")
                self.assertEqual(offline["mode"], "offline")
                self.assertTrue(offline["citations"])
                self.assertTrue(offline["context_token"])
            for extra in [{"brief_scene": "todos"}, {"brief_scene": ["project"]},
                          {"summary_action": "done"}, {"context": {"route": "/projects"}},
                          {"context": {**ctx, "project_id": self.second.pk}}]:
                response = self.client.post("/api/assistant/ask", {"question": q, "brief_scene": "project",
                                            "context": ctx, **extra}, content_type="application/json")
                self.assertEqual(response.status_code, 400)
            self.meeting.voided_at = timezone.now()
            self.meeting.save()
            agenda, text = pages["agenda"]
            stale = self.ask(text, context=agenda, brief_scene="agenda")
            self.assertFalse(stale["citations"])
            self.assertEqual(stale["mode"], "offline")
            WritingPolicy.objects.filter(pk=1).update(enabled_scenes=[])
            blocked = self.ask(q, context=ctx, brief_scene="project")
            self.assertEqual(blocked["mode"], "offline")
            self.assertTrue(blocked["citations"])
            self.assertIn("关闭", blocked["fallback_notice"])
            self.assertFalse(calls)
        with mock_gateway([native_call("get_page_brief", scene="project")]) as calls:
            typed = self.ask(q, context=ctx)
            self.assertEqual(len(calls), 1)
            self.assertNotIn("等待演练窗口", str(calls))
            self.assertEqual(typed["mode"], "offline")

    def test_changed_brief_material_cannot_be_signed_as_current(self):
        ctx, q = self.brief_pages()["workbench"]

        def edit_during_generation(payload):
            self.brief_task.block_reason = "演练更新了"
            self.brief_task.save()
            return "过期分析内容"

        with mock_gateway(edit_during_generation) as calls:
            result = self.ask(q, context=ctx, brief_scene="workbench")
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["mode"], "offline")
            self.assertNotIn("过期分析内容", result["answer"])
            self.assertNotIn("chat_signature", result)

    def test_brief_comparison_and_replay_pin_each_original_object(self):
        ctx, q = self.brief_pages()["project"]
        stage = Milestone.objects.create(project=self.second, title="第二批")
        Todo.objects.create(milestone=stage, assignee=self.user, title="对照项", end_date=timezone.localdate())
        other = {"route": f"/projects/{self.second.pk}", "project_id": self.second.pk}
        with mock_gateway(["首次确认", native_call("get_page_brief", scene="project"),
                           native_call("get_page_brief", scene="project", use_previous=True),
                           "已对比", {"tool": "analyze"}, "重新核对两项"]) as turns:
            self.ask(q, context=ctx, brief_scene="project")
            compared = self.ask("现在这个项目与刚才的比较", context=other)
            self.assertEqual([t["scope"] for t in compared["agent"]["tools_used"]],
                             [self.second.name, self.first.name])
            replay = self.ask("重新核对一下", context={"route": "/todos"})
            self.assertEqual([t["scope"] for t in replay["agent"]["tools_used"]],
                             [self.second.name, self.first.name])
            self.assertEqual(len(turns), 6)
            self.assertIn("对照项", str(turns[-1]))
            self.assertIn("主备路径复核", str(turns[-1]))

    def test_clarification_after_brief_rechecks_records_and_does_not_forward_old_content(self):
        self.brief_pages()
        clarify = {"action": "clarify", "question": "需要看刚才的专属事项吗？"}
        with mock_gateway([native_call("get_page_brief", scene="workbench"), clarify, "好。"]) as turns:
            result = self.ask("请读今日简报")
            self.assertEqual(result["agent"]["tool"], "clarify")
            self.ask("继续")
            self.assertNotIn("刚才的专属事项", str(turns[-1]))
        self.history.clear()

        def stale(payload):
            if payload["messages"][-1]["role"] == "user":
                return native_call("get_page_brief", scene="workbench")
            self.brief_task.block_reason = "最新变更"
            self.brief_task.save()
            return clarify

        with mock_gateway(stale):
            result = self.ask("请读今日简报")
            self.assertEqual(result["mode"], "offline")
            self.assertNotIn("刚才的专属事项", result["answer"])
            self.assertNotIn("chat_signature", result)

    def test_disabled_empty_brief_in_batch_does_not_send_its_title(self):
        self.brief_pages()
        WritingPolicy.objects.filter(pk=1).update(enabled_scenes=[])
        batch = native_call("get_page_brief", scene="project")
        other = native_call("query_tasks", scope="mine")["tool_calls"][0]
        batch["tool_calls"].append({**other, "id": "call_2"})
        with mock_gateway([batch, "不能采用"]) as calls:
            result = self.ask("看看这个项目和我的任务",
                              context={"route": f"/projects/{self.second.pk}", "project_id": self.second.pk})
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["mode"], "offline")
            self.assertNotIn(self.second.name, str(calls))

    def test_personal_report_conversation_json(self):
        self.personal_report_conversation()

    def test_personal_report_conversation_sse(self):
        self.stream = True
        self.personal_report_conversation()

    def personal_report_conversation(self):
        today = timezone.localdate()
        day = today.isoformat()
        stage = Milestone.objects.create(project=self.first, title="验证")
        other_stage = Milestone.objects.create(project=self.second, title="复检")
        done = Todo.objects.create(milestone=stage, assignee=self.user, title="核对流量", end_date=today)
        done.status, done.completed_at = "done", timezone.now()
        done.work_notes = {"outcome": "蓝雀演练通过"}
        done.save()
        snapshots = WorkHistory.objects.filter(kind="todo", record_id=done.pk, person_id=self.user.pk).order_by("pk")
        self.assertEqual([h.snapshot["done"] for h in snapshots], [False, True])
        self.assertEqual(snapshots.last().snapshot["work"], done.work_notes)
        pending = Todo.objects.create(milestone=stage, assignee=self.user, title="复查回切", end_date=today,
                                      block_reason="等待切换窗口")
        overdue = Todo.objects.create(milestone=other_stage, assignee=self.other, title="外组容量核查",
                                      end_date=today - timedelta(days=1))
        peer = Todo.objects.create(milestone=stage, assignee=self.other, title="旁路巡检", end_date=today,
                                   status="done", completed_at=timezone.now(), work_notes={"outcome": "紫燕校验通过"})

        _, _, mine = self.tool_turn("我今天有哪些任务？", native_call("query_tasks", scope="mine",
                                                                    period="today", date_by="due"),
                                    "今天要核对流量、复查回切。")
        self.assertEqual((mine["scope"], mine["count"]), ("本人", 2))
        for value in (day, done.title, pending.title):
            self.assertIn(value, mine["facts"])
        self.assertNotIn(peer.title, mine["facts"])
        _, _, all_projects = self.tool_turn("全部项目有哪些逾期任务？",
                                            native_call("query_tasks", scope="all", status="overdue"),
                                            "查到外组的逾期任务。")
        self.assertEqual((all_projects["scope"], all_projects["count"]), ("全站", 1))
        self.assertIn(overdue.title, all_projects["facts"])
        self.assertNotIn(pending.title, all_projects["facts"])

        original = "帮我生成今天的总结"
        clarify = "你想写今天的工作总结，还是汇总刚才查到的逾期事项？"
        with mock_gateway([chat_answer("你好！"), {"action": "clarify", "question": clarify}]) as requests:
            greeting = self.ask("你好")
            self.assertEqual(greeting["kind"], "chat")
            self.assertTrue(greeting["chat_signature"])
            reply = self.ask(original)
        self.assertEqual((reply["agent"]["tool"], reply["answer"]), ("clarify", clarify))
        self.assertTrue(reply["context_token"])
        self.assertTrue(reply["chat_signature"])
        self.assertIn({"role": "assistant", "content": greeting["answer"]}, requests[-1]["messages"])
        self.assertIn("overdue", requests[-1]["messages"][0]["content"])

        tool = "get_personal_work_summary_material"
        report, messages, full = self.tool_turn("我说的是工作总结", native_call(tool, date_range="today"),
                                                "蓝雀演练通过，复查回切还在等待切换窗口。")
        self.assertIn(original, messages[0]["content"])
        self.assertEqual(messages[-3:-1], [{"role": "user", "content": original},
                                         {"role": "assistant", "content": clarify}])
        self.assertIn("蓝雀演练通过", full["facts"])
        # A follow-up must read the new snapshot, even when the previous answer is still signed.
        done.work_notes = {"outcome": "蓝雀复验通过"}
        done.save(update_fields=["work_notes"])
        brief, messages, shortened = self.tool_turn("精简一下", native_call(tool), "蓝雀复验通过，回切待确认。")
        self.assertNotIn(report["answer"], str(messages))
        self.assertNotIn("蓝雀演练通过", str(messages))
        self.assertIn({"role": "user", "content": "我说的是工作总结"}, messages)
        self.assertIn(tool, messages[-2]["content"])
        self.assertIn(f"{day} 至 {day}", messages[0]["content"])
        self.assertNotIn(original, messages[0]["content"])
        self.assertIn("蓝雀复验通过", shortened["facts"])
        self.assertNotIn("蓝雀演练通过", shortened["facts"])
        last, messages, completed = self.tool_turn("只留已完成", native_call(tool, status_filter="done"),
                                                  "蓝雀复验通过。")
        self.assertNotIn(brief["answer"], str(messages))
        self.assertIn({"role": "user", "content": "精简一下"}, messages)
        self.assertIn(tool, messages[-2]["content"])
        for excluded in (brief["answer"], report["answer"], pending.title, pending.block_reason):
            self.assertNotIn(excluded, str(self.generation))
        self.assertEqual(completed["stats"]["matched_total"], 1)
        self.assertEqual(completed["stats"]["by_status"]["done"], 1)
        for result, evidence in ((report, full), (brief, shortened), (last, completed)):
            self.assertEqual(evidence["scope"], f"本人 · {day}")
            self.assertIn(f"个人日报素材 · {self.user.first_name} · {day}", evidence["facts"])
            self.assertIn(done.title, evidence["facts"])
            for value in (peer.title, peer.work_notes["outcome"], overdue.title, self.other.first_name):
                self.assertNotIn(value, evidence["facts"])
                self.assertNotIn(value, str(result["citations"]))
        for evidence in (full, shortened):
            self.assertIn(pending.title, evidence["facts"])
            self.assertIn(pending.block_reason, evidence["facts"])
        self.assertEqual(completed["count"], 1)
        self.assertIn("仅已完成", completed["facts"])
        self.assertIn("蓝雀复验通过", completed["facts"])
        self.assertNotIn(pending.title, completed["facts"])
        self.assertNotIn(pending.block_reason, completed["facts"])
        self.assertEqual([c["title"] for c in last["citations"] if c["type"] == "todo"], [done.title])

    def test_unresolved_scope_does_not_reuse_previous_project_or_fall_back_to_all(self):
        self.tool_turn("先查网关演练", native_call("query_tasks", project_name=self.first.name),
                       "没有符合条件的任务。", status="empty")
        for field in ("project_name", "assignee_name"):
            with self.subTest(field=field), mock_gateway([
                native_call("query_tasks", **{field: "不存在的目标"}),
                native_call("query_tasks", status="overdue"),
            ]) as requests:
                missing = self.ask("改看另一个对象")
                self.assertEqual(missing["agent"]["tools_used"][0]["status"], "not_found")
                self.assertTrue(missing["context_token"])
                reply = self.ask("只看逾期")
                self.assertEqual(reply["agent"]["tools_used"][0]["status"], "ambiguous")
                self.assertEqual(len(requests), 2)
                self.assertNotIn(self.first.name, str(requests[-1]))
                self.assertNotIn(self.first.name, str(reply["citations"]))
                self.assertNotIn("有三项逾期", reply["answer"])
                self.assertIn("明确", reply["answer"])
        _, _, resolved = self.tool_turn("明确查存储复核项目", native_call("query_tasks", project_name=self.second.name + "项目"),
                                       "没有符合条件的任务。", status="empty")
        self.assertEqual(resolved["scope"], self.second.name)
        exact = Project.objects.create(name=self.second.name + "项目", reporter=self.user)
        _, _, resolved = self.tool_turn("明确查全名", native_call("query_tasks", project_name=exact.name),
                                       "没有符合条件的任务。", status="empty")
        self.assertEqual(resolved["scope"], exact.name)

    def test_only_referenced_result_supplies_displayed_citations(self):
        with mock_gateway([
            native_call("get_project_brief", project_name=self.first.name),
            native_call("get_project_brief", project_name=self.second.name),
            site_answer("只看第二个项目。", 2),
        ]):
            result = self.ask("看看第二个项目。")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(len(result["agent"]["tools_used"]), 2)
        self.assertIn(self.second.name, str(result["citations"]))
        self.assertNotIn(self.first.name, str(result["citations"]))

    def test_note_order_then_empty_project_clears_selection_and_rejects_old_buttons(self):
        older = ProjectNote.objects.create(project=self.first, author=self.other, title="延迟排查", content="核查蓝雀队列。")
        newer = ProjectNote.objects.create(project=self.first, author=self.other, title="连接巡检", content="复核白鹭连接数。")
        found, _, _ = self.tool_turn("查一下网关演练项目的经验", native_call("search_notes", project_name=self.first.name),
                                     "找到了相关经验。")
        self.assertEqual([r["title"] for r in found["list_meta"]["rows"]], [newer.title, older.title])
        original = list(self.history)
        self.stream = True
        for index, selected, excluded in ((2, older, newer), (1, newer, older)):
            result, _, data = self.tool_turn("第二篇讲什么？" if index == 2 else "那第一篇呢？",
                                             native_call("read_notes", ref_indices=[index]), selected.content)
            self.assertEqual([c["title"] for c in result["citations"]], [selected.title])
            self.assertIn(selected.content, data["facts"])
            self.assertNotIn(excluded.content, data["facts"])

        empty, _, data = self.tool_turn("改查存储复核项目的经验", native_call("search_notes", project_name=self.second.name),
                                        "没有符合条件的经验。", status="empty")
        self.assertEqual(empty["list_meta"]["total"], 0)
        self.assertIn(self.second.name, data["facts"])
        missing, messages, data = self.tool_turn("第一篇讲什么？", native_call("read_notes", ref_indices=[1]),
                                                "当前没有已检索的经验列表，请先搜索经验文章。", status="not_found")
        self.assertEqual((data["count"], missing["citations"]), (0, []))
        for note in (older, newer):
            self.assertNotIn(note.title, messages[0]["content"])
            self.assertNotIn(note.content, data["facts"])
            self.assertNotIn(note.content, str(missing))

        button = {"route": "/knowledge", "project_id": self.first.pk, "note_id": newer.pk, "list_ref_index": 1}

        def reject(history, **changes):
            result = self.ask("第一篇讲什么？", context={**button, **changes}, history=history)
            self.assertEqual((result["mode"], result["citations"]), ("offline", []))
            self.assertIn("失效", result["answer"])
            for note in (older, newer):
                self.assertNotIn(note.content, str(result))

        with mock_gateway([]) as requests:
            reject(self.history[-10:])
            reject(original, list_ref_index=2)
            reject(original, project_id=self.second.pk)
            self.client.force_login(self.other)
            reject(original)
            self.client.force_login(self.user)
            ProjectNote.objects.filter(pk=newer.pk).update(deleted_at=timezone.now())
            reject(original)
        self.assertEqual(requests, [])
