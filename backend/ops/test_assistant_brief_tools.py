"""Page brief tools reuse authorized preview material without invoking a writing model."""
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import assistant_tools as tools, writing, writing_sources
from .models import Meeting, Milestone, Person, Project, Report, Todo


class PageBriefContractTests(SimpleTestCase):
    def test_scene_is_required_and_the_model_cannot_select_ids_or_writing_options(self):
        for args in (
            {}, {"scene": "summary"}, {"scene": "analytics", "use_previous": 1},
            {"scene": "project", "project_id": 7}, {"scene": "agenda", "meeting_id": 8},
            {"scene": "workbench", "scope": "team"}, {"scene": "project", "layout": "projects"},
        ):
            with self.subTest(args=args):
                self.assertTrue(tools.validate_tool_call("get_page_brief", args)[2])

    def test_only_the_selected_context_or_matching_previous_scene_can_supply_ids(self):
        user = Person(pk=1, username="example")
        with patch.object(writing_sources, "material") as read:
            for scene, key in (("project", "project_id"), ("agenda", "meeting_id")):
                for pk in (None, 0, -1, True, "7", 2**63):
                    with self.subTest(scene=scene, pk=pk):
                        valid = {key: 8}
                        invalid = {key: pk, "route": "/projects/7" if scene == "project" else "/meetings/7"}
                        for previous, current, old in ((False, invalid, valid), (True, valid, invalid)):
                            result = tools.execute_tool(
                                user, "get_page_brief", {"scene": scene, "use_previous": previous},
                                context=current, state={"page_brief": {"scene": scene, **old},
                                                        "project": 7, "meetings": [7]},
                            )
                            self.assertEqual(result["status"], "not_found")
                for old in (None, {"scene": "workbench", key: 7}):
                    result = tools.execute_tool(
                        user, "get_page_brief", {"scene": scene, "use_previous": True},
                        context={key: 7}, state={"page_brief": old},
                    )
                    self.assertEqual(result["status"], "not_found")
            read.assert_not_called()


class PageBriefReadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Person.objects.create(username="brief_owner", first_name="简报成员")
        cls.peer = Person.objects.create(username="brief_peer", first_name="负载测试成员")
        cls.project = Project.objects.create(name="银杏演练", reporter=cls.user, risk="依赖窗口")
        cls.other = Project.objects.create(name="另一项目", reporter=cls.peer)
        cls.stage = Milestone.objects.create(title="联调阶段", project=cls.project)
        today = timezone.localdate()
        Todo.objects.create(milestone=cls.stage, assignee=cls.user, title="核对变更", end_date=today,
                            block_reason="等审批 13000002006 qa@example.invalid /projects/876543?tab=board")
        Todo.objects.create(milestone=Milestone.objects.create(title="其他阶段", project=cls.other),
                            assignee=cls.peer, title="其他任务", end_date=today - timedelta(days=1))
        meeting = dict(kind="week", start_date=today, end_date=today)
        cls.report = Report.objects.create(**meeting, project=cls.project, progress="汇报演练完成")
        cls.meeting = Meeting.objects.create(**meeting, title="银杏周会", host=cls.user, status="locked",
                                             agenda=[{"project_id": cls.project.pk, "minutes": 5}])
        cls.other_meeting = Meeting.objects.create(**meeting, title="另一周会", host=cls.peer, status="locked",
                                                   agenda=[{"project_id": cls.other.pk, "minutes": 5}])

    def test_four_scenes_use_the_preview_snapshot_and_keep_local_statistics_and_routes_private(self):
        context = {"project_id": self.project.pk, "meeting_id": self.meeting.pk}
        for scene, extra, expected in (
            ("workbench", {}, "核对变更"),
            ("project", {"layout": "projects", "scope": "project", "project_id": self.project.pk}, "依赖窗口"),
            ("analytics", {"layout": "projects"}, "已逾期"),
            ("agenda", {"meeting_id": self.meeting.pk}, "汇报演练完成"),
        ):
            with (self.subTest(scene=scene), patch.object(writing, "generate_document") as generate,
                  patch("ops.model_transport.request_turn") as model):
                original = writing_sources.material(self.user, writing_sources.options(
                    {"scene": scene, "style": "brief", **extra}), {})
                result = tools.execute_tool(self.user, "get_page_brief", {"scene": scene}, context=context)
                generate.assert_not_called()
                model.assert_not_called()
                self.assertEqual((result["status"], result["count"]), ("ok", 1))
                self.assertEqual(result["_source_hash"], writing.source_fingerprint(original))
                self.assertEqual(result["local_metrics"], original["brief"])
                self.assertIn(original["brief"], result["summary"])
                self.assertIn(expected, result["facts"])
                self.assertEqual(result["citations"][0]["route"], original["citations"][0]["route"])
                self.assertEqual(result["state_patch"]["tool"], "page_brief")
                self.assertNotIn(result["_source_hash"], str(result["state_patch"]))
                outbound = str({k: result.get(k) for k in ("args", "facts", "stats", "scope", "count")})
                for private in (self.peer.first_name, "成员在办工作", "13000002006", "qa@example.invalid",
                                "/projects/", "/meetings/", "876543", "project_id", "meeting_id",
                                "我的未完成事项", "正常项目", "待办共", "个议题", "1 项已逾期"):
                    self.assertNotIn(private, outbound)
                if scene != "analytics":
                    self.assertNotIn(self.other.name, outbound)
                    self.assertNotIn("其他任务", outbound)

    def test_workbench_distinguishes_scheduled_time_from_reporting_period(self):
        period = f"汇报周期 {self.meeting.start_date} 至 {self.meeting.end_date}"
        args = {"scene": "workbench"}
        first = tools.execute_tool(self.user, "get_page_brief", args)
        self.assertIn(f"银杏周会 · 召开时间待定 · {period}", first["facts"])
        self.assertNotIn(self.other_meeting.title, first["facts"])

        scheduled = (timezone.localtime() + timedelta(days=2)).replace(hour=9, minute=30)
        Meeting.objects.filter(pk=self.meeting.pk).update(scheduled_at=scheduled)
        changed = tools.execute_tool(self.user, "get_page_brief", args)
        self.assertIn(f"银杏周会 · 召开时间 {scheduled:%Y-%m-%d %H:%M} · {period}", changed["facts"])
        self.assertNotIn("召开时间待定", changed["facts"])
        self.assertNotEqual(first["_source_hash"], changed["_source_hash"])

    def test_agenda_groups_report_and_stages_under_one_topic_and_keeps_totals_local(self):
        Report.objects.filter(pk=self.report.pk).update(risk="回执缺失", plans="计划复核")
        result = tools.execute_tool(self.user, "get_page_brief", {"scene": "agenda"},
                                    context={"meeting_id": self.meeting.pk})
        facts = result["facts"]
        self.assertEqual(facts.count("【议题】银杏演练"), 1)
        for expected in ("「项目汇报」", "汇报进展 · 汇报演练完成", "汇报风险 · 回执缺失",
                         "汇报计划 · 计划复核", "「联调阶段」", "核对变更"):
            self.assertIn(expected, facts)
        self.assertIn("共 1 个议题", result["local_metrics"])
        self.assertNotIn("个议题", facts)
        self.assertNotIn(self.other.name, facts)

    def test_followup_reads_fresh_material_for_the_old_id_and_never_falls_back_when_unavailable(self):
        for scene, key, entity, other, field in (
            ("agenda", "meeting_id", self.meeting, self.other_meeting, "voided_at"),
            ("project", "project_id", self.project, self.other, "deleted_at"),
        ):
            with self.subTest(scene=scene):
                first = tools.execute_tool(self.user, "get_page_brief", {"scene": scene}, context={key: entity.pk})
                state = first["state_patch"]
                self.assertEqual(state["page_brief"], {"scene": scene, key: entity.pk})
                if scene == "project":
                    self.assertEqual(state["project"], entity.pk)
                    Project.objects.filter(pk=entity.pk).update(risk="待复核新窗口")
                else:
                    self.assertEqual(state["meetings"], [entity.pk])
                    Report.objects.filter(pk=self.report.pk).update(progress="待复核新窗口")
                args = {"scene": scene, "use_previous": True}
                result = tools.execute_tool(self.user, "get_page_brief", args, context={key: other.pk}, state=state)
                self.assertIn("待复核新窗口", result["facts"])
                self.assertNotIn("另一", result["summary"])
                self.assertNotEqual(first["_source_hash"], result["_source_hash"])
                self.assertEqual(result["state_patch"]["page_brief"], state["page_brief"])
                type(entity).objects.filter(pk=entity.pk).update(**{field: timezone.now()})
                missing = tools.execute_tool(self.user, "get_page_brief", args, context={key: other.pk}, state=state)
                self.assertEqual(missing["status"], "not_found")
                self.assertFalse(missing["citations"])
                self.assertFalse(missing["state_patch"])

    def test_empty_material_and_inactive_account_do_not_expose_other_work(self):
        empty = Project.objects.create(name="空项目", reporter=self.user)
        result = tools.execute_tool(self.user, "get_page_brief", {"scene": "project"},
                                    context={"project_id": empty.pk})
        self.assertEqual((result["status"], result["count"]), ("empty", 0))
        self.assertIn("待办共 0 项", result["summary"])
        self.user.is_active = False
        denied = tools.execute_tool(self.user, "get_page_brief", {"scene": "project", "use_previous": True},
                                    state={"page_brief": {"scene": "project", "project_id": self.project.pk}})
        self.assertEqual(denied["status"], "error")
        self.assertFalse(denied["citations"])
        self.assertNotIn(self.project.name, str(denied))

    def test_truncated_evidence_keeps_full_local_totals_and_original_source_hash(self):
        Todo.objects.bulk_create([
            Todo(milestone=self.stage, assignee=self.user, title=f"容量演练 {i}", block_reason="长文本" * 60)
            for i in range(55)
        ])
        original = writing_sources.material(self.user, writing_sources.options({"scene": "workbench"}))
        result = tools.execute_tool(self.user, "get_page_brief", {"scene": "workbench"})
        self.assertEqual(result["_source_hash"], writing.source_fingerprint(original))
        self.assertLessEqual(len(result["facts"]), 8000)
        self.assertIn("仅列部分材料", result["facts"])
        self.assertIn("我的未完成事项 56 项", result["summary"])
        self.assertEqual(len(result["citations"]), 12)
