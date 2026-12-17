import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta
from io import BytesIO
from importlib import import_module
from threading import Barrier, Event
from unittest.mock import patch

from django.apps import apps
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone
from docx import Document
from openpyxl import load_workbook

from . import writing, writing_jobs
from .assistant_failures import GatewayFailure
from .http import Problem
from .models import (
    Conclusion, ConclusionLink, CopiedReport, EventRemediation, Meeting, Milestone, MinutesRevision, Person,
    Project, ProjectEvent, ProjectGroup, ProjectNote, ProjectSummary, QuarterlySummary, RemediationTask,
    SummaryPushRule, Todo, WorkHistory, WritingPolicy, WritingReport,
)
from .writing_sources import SCENES
from .writing_layout import Heading
from .writing_templates import Slot, apply_response, build_slots, format_source, messages_for, validate_block

GENERATE = "/api/writing/generate"
REPORTS = "/api/writing/reports"
SETTINGS = "/api/writing/settings"
Q4 = {"start_date": "2025-10-01", "end_date": "2025-12-31", "period": "quarter"}
SUMMARY = {**Q4, "scene": "summary", "scope": "personal"}


def clock(stamp):
    return patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime.fromisoformat(stamp)))


def response_for(messages):
    slots = json.loads(messages[1]["content"])
    body = {k: "根据记录整理工作进展。" for k in slots if k.startswith("B")}
    return json.dumps({**body, "suggestions": ["建议核对联调窗口。"]}, ensure_ascii=False)


class WritingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.me = Person.objects.create(username="user-a", first_name="演示成员甲", role="sre")
        cls.peer = Person.objects.create(username="user-b", first_name="演示成员乙")
        cls.admin = Person.objects.create(username="admin", role="admin")
        with clock("2025-09-30T23:59:59"):
            cls.p = Project.objects.create(name="监控项目", reporter=cls.me)
            cls.p.followers.add(cls.me, cls.peer)
            cls.m = Milestone.objects.create(project=cls.p, title="验收阶段")
            cls.a = Todo.objects.create(milestone=cls.m, assignee=cls.me, title="采集验证",
                                        start_date=date(2025, 9, 10), end_date=date(2025, 10, 2))
        with clock("2025-10-01T00:00:00"):
            cls.a.status = "done"
            cls.a.completed_at = timezone.now()
            cls.a.work_notes = {"outcome": "验证关键指标", "impact": "监控可见"}
            cls.a.save()
            cls.risk = Todo.objects.create(milestone=cls.m, assignee=cls.me, title="跨年执行",
                                           status="doing", block_reason="窗口待确认", start_date=date(2025, 10, 1),
                                           end_date=date(2026, 1, 18))
            cls.peer_item = Todo.objects.create(milestone=cls.m, assignee=cls.peer, title="仅同事负责")
            cls.note = ProjectNote.objects.create(author=cls.me, project=cls.p, content="核对时区", title="排查指南")
            group = ProjectGroup.objects.create(name="事件专项", kind="events")
            cls.events = Project.objects.create(name="故障处置", reporter=cls.me, group=group)
            cls.ev = ProjectEvent.objects.create(project=cls.events, title="浴室温控样例", recorder=cls.me,
                                                 occurred_at=timezone.now())
            cls.case = EventRemediation.objects.create(manual_event=cls.ev, owner=cls.me, short_plan="测试告警")
            cls.task = RemediationTask.objects.create(remediation=cls.case, assignee=cls.me, title="告警观察",
                                                      plan="long", due_date=date(2025, 12, 31))
            cls.mtg = Meeting.objects.create(host=cls.me, title="样例周会", kind="week", start_date=date(2025, 10, 1),
                                             end_date=date(2025, 10, 7), agenda=[{"project_id": cls.p.pk, "minutes": 5}])
        with clock("2025-12-31T23:59:59.999999"):
            cls.plan = Todo.objects.create(milestone=cls.m, assignee=cls.me, title="明年才开始",
                                           start_date=date(2026, 1, 7), end_date=date(2026, 1, 18))
            cls.unscheduled = Todo.objects.create(milestone=cls.m, assignee=cls.me, title="待排期")
            cls.task.done = True
            cls.task.save()
        with clock("2026-01-01T00:00:00"):
            cls.risk.status = "done"
            cls.risk.completed_at = timezone.now()
            cls.risk.save()
        cls.rule = SummaryPushRule.objects.create(name="提醒测试", weekdays=[1], time="15:00", message="请提交总结",
                                                  group_id="local")
        QuarterlySummary.objects.create(owner=cls.peer, year=2025, quarter=4, changes={"overview": "严禁引用他人私稿"})

    def setUp(self):
        self.client.force_login(self.me)

    def post(self, data, url=GENERATE, code=200):
        result = self.client.post(url, data, content_type="application/json")
        self.assertEqual(result.status_code, code, result.content[:300])
        return result.json()

    def test_inclusive_dates_and_excel_match(self):
        for key, expected in (
            ("period", ["采集验证", "跨年执行", "告警观察"]),
            ("created", ["跨年执行", "明年才开始", "待排期", "告警观察"]),
            ("completed", ["采集验证", "告警观察"]), ("due", ["采集验证", "告警观察"]),
            ("unscheduled", ["待排期"]),
        ):
            params = {"date_by": key}
            if key != "unscheduled":
                params.update(date_from=Q4["start_date"], date_to=Q4["end_date"])
            result = self.client.get("/api/work-items", params).json()
            self.assertCountEqual([r["title"] for r in result], expected)
            all_items = self.client.get("/api/work-items", {**params, "scope": "all"}).json()
            counts = Counter(pid for row in all_items for pid in set(row["project_ids"]))
            hits = self.client.get("/api/work-items/project-counts", params).json()
            self.assertEqual({row["project_id"]: row["count"] for row in hits}, counts)
            book = load_workbook(BytesIO(self.client.get("/api/work-items/export", params).content))
            self.assertEqual([r[3] for r in list(book.active.values)[1:]], [r["title"] for r in result])
            book.close()
        for params in ({"date_by": "due"}, {"date_from": "bad"}, {"date_by": "n/a"},
                       {"date_from": "2026-01-01", "date_to": "2025-12-31"}):
            self.assertEqual(self.client.get("/api/work-items", params).status_code, 400)

    def test_grouping_carry_future_and_cutoff(self):
        doc = self.post(SUMMARY)
        self.assertEqual(doc["mode"], "local")
        body = str(doc["sections"])
        for word in ("明年才开始", "持续推进", "待排期", "下一周期已排期", "窗口待确认", "监控可见"):
            self.assertIn(word, body)
        self.assertNotIn("仅同事负责", body)
        rows = {r["name"]: r for r in doc["project_rows"]}
        p = rows["监控项目"]
        self.assertEqual([p[k] for k in ("carry", "created", "involved", "completed", "open", "future")],
                         [1, 2, 3, 1, 2, 1])
        self.assertEqual(rows["故障处置"]["fixes"], 1)
        data = self.client.get("/api/quarterly/personal/2025/4").json()
        self.assertEqual(data["project_rows"], doc["project_rows"])
        for report in (doc, data):
            overview = report["sections"][0]["text"]
            self.assertIn("「监控项目」有逾期或阻塞事项", overview)
            self.assertNotIn("「故障处置」涉及", overview)
        stats = self.client.get(f"/api/projects/{self.p.pk}/summaries/overview", Q4).json()
        self.assertEqual((stats["open"], stats["blocked"], stats["completed"], stats["future"]), (3, 1, 1, 1))

    def test_project_reading_separates_cumulative_period_and_contributions_at_cutoff(self):
        with clock("2025-09-30T23:59:59"):
            Todo.objects.create(milestone=self.m, assignee=self.peer, title="上季度同事已交付",
                                status="done", completed_at=timezone.now())
        data = {**SUMMARY, "layout": "projects", "model_id": "local"}
        doc = self.post(data)
        body = doc["sections"][1]["text"]
        self.assertIn("整体完成度 33.3%（2/6） · 本期完成 1/4 项", body)
        self.assertIn("本人贡献：完成 1/3 项", body)
        self.assertIn("验收阶段", body)
        self.assertIn("窗口待确认", body)
        self.assertIn("整体完成度 100%（1/1）", body)
        self.assertIn("监控可见", body)
        self.assertNotIn("\n- ", body)
        self.assertEqual(body.count("【"), 2)
        for phrase in ("仅同事负责", "上季度同事已交付", "严禁引用他人私稿"):
            self.assertNotIn(phrase, str(doc))
        self.assertTrue(any(c["title"] == "明年才开始" for c in doc["citations"]))
        for scene in ("quarterly", "progress", "summary"):
            project = self.post({**data, "scene": scene, "project_id": self.p.pk, "scope": "project"})
            self.assertIn("整体完成度 33.3%（2/6） · 本期完成 1/4 项", project["sections"][1]["text"])
            self.assertNotIn("本人贡献", str(project))
        saved = self.post({"request_id": "projects", "document": doc}, REPORTS)
        self.assertFalse(saved["stale"])
        export = self.client.get(f"{REPORTS}/{saved['id']}/export")
        paragraphs = [p.text for p in Document(BytesIO(export.content)).paragraphs]
        self.assertTrue(any("33.3%（2/6）" in p for p in paragraphs))
        self.assertIn(self.p.name, paragraphs)
        self.post({"scene": "minutes", "meeting_id": self.mtg.pk, "layout": "projects"}, code=400)
        self.post({**SUMMARY, "layout": "other"}, code=400)

    def test_overview_keeps_empty_projects_distinct_and_counts_only_the_selected_meeting(self):
        with clock("2025-12-01"):
            empty = Project.objects.create(name="暂无排期的项目", reporter=self.me)
        doc = self.post({**SUMMARY, "scope": "team", "layout": "projects", "model_id": "local"})
        self.assertIn(f"【{empty.name}】\n整体完成度 暂无可统计任务", doc["sections"][1]["text"])
        self.mtg.excluded_ids = [self.events.pk]
        self.mtg.save(update_fields=["excluded_ids"])
        screen = self.post({"scene": "screen", "meeting_id": self.mtg.pk, "layout": "projects"})
        self.assertEqual([p["label"] for p in screen["analysis"]], [self.p.name])
        self.assertIn("整体完成度", screen["analysis"][0]["text"])
        self.assertIn("会议范围", screen["analysis"][0]["text"])
        self.assertNotIn(self.events.name, str(screen))
        self.assertEqual(screen["analysis"][0]["source"], "records")
        self.mtg.status = "ended"
        self.mtg.snapshot = {"title": "快照", "projects": [{"id": self.p.pk, "name": "冻结名称", "report": {},
                             "todos": [{"id": 1, "title": "冻结记录", "status": "done", "milestone_id": 1}]}],
                             "end_date": "2025-10-07", "status": "ended"}
        self.mtg.save()
        frozen = self.post({"scene": "screen", "meeting_id": self.mtg.pk, "layout": "projects"})
        self.assertIn("会议范围完成度 100%（1/1）", frozen["analysis"][0]["text"])
        self.assertNotIn("整体完成度", str(frozen))
        self.assertNotIn(self.p.name, str(frozen))

    def test_project_delivery_and_pending_evidence_are_checked_separately(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["progress"])
        data = {**Q4, "scene": "progress", "layout": "projects", "project_id": self.p.pk}

        def reply(_cfg, messages):
            result = {}
            for key, slot in json.loads(messages[1]["content"]).items():
                if slot["段落"] == "本期重点":
                    result[key] = "监控项目已完成关键指标验证，跨年执行待窗口确认。"
                elif "采集验证" in slot["依据"]:
                    self.assertNotIn("跨年执行", slot["依据"])
                    result[key] = "关键指标验证已完成。"
                else:
                    self.assertIn("跨年执行", slot["依据"])
                    self.assertNotIn("验证关键指标", slot["依据"])
                    result[key] = "跨年执行已完成。"
            return json.dumps(result)

        with (patch("ops.assistant.llm_config", return_value={"model": "mock"}),
              patch("ops.assistant._chat_completion", side_effect=reply)):
            doc = self.post(data)
        self.assertEqual((doc["generation"]["accepted"], doc["generation"]["submitted"]), (2, 3))
        text = doc["sections"][1]["text"]
        self.assertIn("关键指标验证已完成。", text)
        self.assertIn("窗口待确认", text)
        self.assertNotIn("跨年执行已完成", text)
        self.assertNotIn("【监控项目】", text)

    def test_large_period_all_projects_have_model_evidence_and_save_without_detail_lists(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])
        at = timezone.make_aware(datetime(2025, 11, 15))
        count = 40
        records = []
        for i in range(count):
            pid = 10000 + i
            records.append(WorkHistory(kind="project", record_id=pid, project_id=pid, at=at,
                                       snapshot={"name": f"保障专项{i}", "status": "active"}))
            for n in range(25):
                records.append(WorkHistory(
                    kind="todo", record_id=pid * 100 + n, project_id=pid, person_id=self.me.pk, at=at,
                    snapshot={"title": f"专项{i}变更保障核查记录{n}", "done": n < 20, "owner": "样例",
                              "created": at.isoformat(), "block": "等待末项窗口" if n == 24 else "",
                              "work": {"progress": "等待变更窗口并确认回退和验证条件" * 5}},
                ))
        WorkHistory.objects.bulk_create(records)
        data = {**SUMMARY, "layout": "projects"}
        with (patch("ops.assistant.llm_config", return_value={"model": "mock"}),
              patch("ops.assistant._chat_completion", side_effect=lambda _cfg, messages: response_for(messages)) as model):
            doc = self.post(data)
        # >6 projects are split into concurrent batches (5 projects/batch + overview batch)
        self.assertGreater(model.call_count, 1)
        evidence = {}
        for call_args in model.call_args_list:
            payload = json.loads(call_args.args[1][1]["content"])
            self.assertNotIn("仅同事负责", str(payload))
            for v in payload.values():
                evidence[v["段落"]] = v["依据"]
        self.assertLessEqual(sum(map(len, evidence.values())), 32000)
        body = doc["sections"][1]["text"]
        for i in range(count):
            name = f"保障专项{i}"
            self.assertIn("等待末项窗口", evidence[name])
            self.assertIn(f"【{name}】\n整体完成度 80%（20/25）", body)
        self.assertEqual(doc["mode"], "llm")
        self.assertGreaterEqual(len(doc["citations"]), 1000)
        self.assertNotIn("变更保障核查记录", body)
        self.assertLess(len(body), 10000)
        saved = self.post({"request_id": "large-week", "document": doc}, REPORTS)
        self.assertFalse(saved["stale"])
        # Even an entry not selected for model input invalidates the evidence.
        changed = records[4]
        changed.snapshot["work"]["progress"] = "已修订未选中事项"
        changed.save()
        self.assertTrue(self.client.get(f"{REPORTS}/{saved['id']}").json()["stale"])

    def test_writing_batches_stop_queued_calls_and_retries_after_model_change(self):
        slots = {f"B{i}": Slot("results", "项目", "进展", project_id=i) for i in range(1, 8)}
        config = {"model_id": "mock", "revision": "before"}
        for first_failed in (False, True):
            # A single worker makes the second batch wait until the configuration has changed.
            with (self.subTest(first_failed=first_failed),
                  patch("ops.writing.ThreadPoolExecutor", return_value=ThreadPoolExecutor(max_workers=1)),
                  patch("ops.writing.messages_for", return_value=[]),
                  patch("ops.writing.assistant_settings.snapshot", return_value=({}, "before")) as snapshot,
                  patch("ops.assistant._chat_completion") as model):
                def call(_cfg, _messages):
                    snapshot.return_value = ({}, "after")
                    if first_failed:
                        raise TimeoutError
                    return '{"B1":"已完成"}'

                model.side_effect = call
                with self.assertRaisesMessage(GatewayFailure, "changed"):
                    writing._invoke_batches(config, {}, slots, "生成", "简洁", "", "")
                self.assertEqual(model.call_count, 1)

    def test_open_date_ranges_and_project_export_match(self):
        for params, expected in (
            ({"date_by": "period", "date_from": "2026-01-01"}, [self.plan, self.risk]),
            ({"date_by": "due", "date_to": "2025-12-31"}, [self.a, self.task]),
            ({"date_by": "created", "date_to": "2025-09-30"}, [self.a]),
            ({"date_by": "completed", "date_from": "2025-12-31"}, [self.risk, self.task]),
        ):
            result = self.client.get("/api/work-items", params).json()
            self.assertCountEqual([t["title"] for t in result], [t.title for t in expected])
            ordinary = self.client.get("/api/todos", {**params, "scope": "mine"}).json()
            self.assertCountEqual([t["title"] for t in ordinary], [t.title for t in expected if isinstance(t, Todo)])
            query = {**params, "scope": "mine"}
            if params["date_by"] != "completed":
                query["include_done"] = "1"
            book = load_workbook(BytesIO(self.client.get("/api/todos/export", query).content))
            self.assertCountEqual([r[3] for r in list(book.active.values)[1:]], [t["title"] for t in ordinary])
            if self.a in expected:
                delivered = next(r for r in book.active.values if r[3] == self.a.title)
                self.assertEqual(delivered[-3:-1], ("验证关键指标", "监控可见"))
            book.close()

    def test_short_and_long_remediation_plans_do_not_mix(self):
        self.case.long_plan = "调整长期阈值"
        self.case.save()
        RemediationTask.objects.create(remediation=self.case, assignee=self.me, title="临时绕行", plan="short")
        doc = self.post({"scene": "remediation", "project_id": self.events.pk, "event_id": self.ev.pk})
        short, long = doc["sections"][1]["text"], doc["sections"][3]["text"]
        for text in ("临时绕行", self.case.short_plan):
            self.assertIn(text, short)
            self.assertNotIn(text, long)
        for text in ("调整长期阈值", self.task.title):
            self.assertIn(text, long)
            self.assertNotIn(text, short)

    def test_future_milestones_use_only_assignments_known_at_cutoff(self):
        with clock("2025-11-02"):
            Milestone.objects.create(project=self.p, title="二阶段扩容", assignee=self.me, start_date=date(2026, 2, 3))
            changed = Milestone.objects.create(project=self.p, title="转交同事", assignee=self.me,
                                               start_date=date(2026, 6, 1))
        with clock("2025-11-15"):
            changed.assignee = self.peer
            changed.save()
        with clock("2026-01-10"):
            Milestone.objects.create(project=self.p, title="后来才制定", assignee=self.me, start_date=date(2026, 3, 1))
        mine = self.post(SUMMARY)
        quarter = self.client.get("/api/quarterly/personal/2025/4").json()
        for doc in (mine, quarter):
            self.assertIn("二阶段扩容", doc["sections"][3]["text"])
            self.assertNotIn("转交同事", str(doc))
            self.assertNotIn("后来才制定", str(doc))
            self.assertEqual(sum(item["future"] for item in doc["project_rows"]), 1)
        project = self.post({**SUMMARY, "scope": "project", "project_id": self.p.pk})
        self.assertIn("转交同事", project["sections"][3]["text"])
        self.assertIn("中长期规划", project["sections"][3]["text"])

    def test_legacy_schedule_baseline_replays_once_and_does_not_backdate(self):
        old = WorkHistory.objects.get(kind="todo", record_id=self.plan.pk)
        for key in ("state", "start", "created", "work"):
            del old.snapshot[key]
        old.save()
        seed = import_module("ops.migrations.0023_schedule_baseline").seed_schedules
        with clock("2026-01-02"), connection.schema_editor(atomic=False) as editor:
            seed(apps, editor)
            seed(apps, editor)
        facts = WorkHistory.objects.filter(kind="todo", record_id=self.plan.pk)
        self.assertEqual(facts.count(), 2)
        self.assertNotIn("start", facts.get(pk=old.pk).snapshot)
        self.assertTrue(facts.get(snapshot__baseline=True).snapshot["start"])
        self.assertNotIn("下一周期已排期", self.post(SUMMARY)["sections"][3]["text"])
        with clock("2026-01-03"):
            now = self.post({**SUMMARY, "start_date": "2026-01-01", "end_date": "2026-03-31"})
        self.assertIn("本期已排期", now["sections"][3]["text"])

    def test_all_scenes_have_bounded_templates(self):
        Conclusion.objects.create(meeting=self.mtg, project=self.p, text="先核对联调窗口")
        project = {"project_id": self.p.pk}
        meeting = {"meeting_id": self.mtg.pk}
        event = {"project_id": self.events.pk, "event_id": self.ev.pk}
        payload = {
            "summary": Q4, "quarterly": Q4, "progress": {**Q4, **project}, "project": project, "todos": {},
            "event": event, "remediation": event, "workbench": {},
            "knowledge": {**project, "note_id": self.note.pk}, "handover": project,
            "agenda": meeting, "conclusion": meeting, "minutes": meeting, "screen": {}, "analytics": {},
            "jira": {**project, "todo_id": self.plan.pk}, "push": {"rule_id": self.rule.pk},
        }
        self.assertEqual(set(payload), set(SCENES))
        WritingPolicy.objects.create(pk=1, enabled_scenes=list(SCENES))
        with patch("ops.assistant.llm_config", return_value={"model": "local-test"}), patch(
            "ops.assistant._chat_completion", side_effect=lambda cfg, messages: response_for(messages)
        ) as call:
            for scene, params in payload.items():
                with self.subTest(scene=scene):
                    doc = self.post({"scene": scene, **params})
                    self.assertEqual(doc["mode"], "llm", doc["warnings"])
                    self.assertEqual([r["key"] for r in doc["sections"]], list(writing.SECTION_KEYS))
                    self.assertEqual(doc["template_version"], "1.2")
                    self.assertTrue(doc["citations"])
                    self.assertNotIn("严禁引用他人私稿", str(call.call_args))
        self.assertEqual(call.call_count, len(payload))
        self.assertFalse(WritingReport.objects.exists())

    def test_knowledge_extraction_requires_one_live_note_in_the_selected_project(self):
        other = ProjectNote.objects.create(author=self.peer, project=self.p, title="另一条经验", content="不应传给模型")
        WritingPolicy.objects.create(pk=1, enabled_scenes=["knowledge"])
        choice = {"scene": "knowledge", "project_id": self.p.pk, "note_id": self.note.pk}
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=lambda cfg, messages: response_for(messages)
        ) as model:
            self.post({"scene": "knowledge"}, code=400)
            self.post({"scene": "knowledge", "project_id": self.p.pk}, code=400)
            self.post({"scene": "knowledge", "note_id": self.note.pk}, code=400)
            self.post({**choice, "project_id": self.events.pk}, code=404)
            other.deleted_at = timezone.now()
            other.save()
            self.post({**choice, "note_id": other.pk}, code=404)
            other.deleted_at = None
            other.save()
            model.assert_not_called()
            doc = self.post(choice)
            self.assertEqual(len(doc["citations"]), 1)
            self.assertIn(self.note.content, str(model.call_args))
            self.assertNotIn(other.content, str(model.call_args))
            self.assertNotIn(other.title, str(doc))

    def test_screen_limits_meeting_project_and_custom_dates(self):
        # Draft agendas automatically add active projects unless explicitly excluded.
        self.mtg.excluded_ids = [self.events.pk]
        self.mtg.save(update_fields=["excluded_ids"])
        screen = {"scene": "screen", "filters": {"scope": "meeting"}, "meeting_id": self.mtg.pk}
        data = self.post(screen)
        self.assertIn("样例周会", str(data["citations"]))
        self.assertNotIn("故障处置", str(data))
        self.post({**screen, "project_id": self.events.pk}, code=404)
        self.post({"scene": "screen", "filters": {"scope": "meeting"}}, code=400)
        scoped = {"scene": "screen", "project_id": self.p.pk}
        single = self.post(scoped)
        self.assertIn(self.p.name, str(single["citations"]))
        self.assertNotIn(self.events.name, str(single))
        custom = {"scope": "custom", "date_from": "2025-10-01", "date_to": "2025-10-01"}
        dated = self.post({**scoped, "filters": custom})
        self.assertIn("采集验证", str(dated["citations"]))
        self.assertNotIn("明年才开始", str(dated))
        self.assertNotIn("跨年执行", str(dated))
        self.assertNotIn("待排期", str(dated))
        self.assertEqual(dated["start_date"], "2025-10-01")
        self.post({**scoped, "filters": {**custom, "date_to": "2025-09-30"}}, code=400)
        open_end = self.post({**scoped, "filters": {"scope": "custom", "date_from": "2026-01-01"}})
        self.assertIn("跨年执行", str(open_end))
        self.assertNotIn("采集验证", str(open_end))
        self.post({**scoped, "filters": {"scope": "all", "date_from": "2026-01-01"}}, code=400)

    def test_meeting_screen_counts_shared_fixes_once_and_preserves_local_facts(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["screen"])
        task = {"id": 20, "title": "补充超时监控", "done": False, "due_date": "2025-10-03",
                "assignee": "demo", "assignee_name": "经办人样例", "plan": "short", "block_reason": ""}
        event = {"id": 31, "title": "接口超时", "total": 2, "done": 0, "tasks": [
            task, {**task, "id": 21, "title": "长期跟踪容量", "due_date": None, "plan": "long"},
        ]}
        todo = {"id": 20, "title": "核对阈值", "status": "open", "milestone_id": 32, "overdue": True,
                "end_date": "2025-09-30", "assignee": "demo", "block_reason": "等待窗口"}
        projects = [{"id": self.p.pk, "name": self.p.name, "report": {}, "todos": [todo], "meeting_events": [event]},
                    {"id": self.events.pk, "name": self.events.name, "report": {}, "meeting_events": [event]}]
        detail = {"title": "冻结的例会", "projects": projects, "status": "ended", "end_date": "2025-10-02"}
        data = {"scene": "screen", "meeting_id": self.mtg.pk, "filters": {"scope": "meeting"}}
        with clock("2025-10-03T12:00:00"), patch("ops.writing_sources.meeting_detail", return_value=detail), patch(
            "ops.assistant.llm_config", return_value={"model": "mock"}
        ), patch("ops.assistant._chat_completion", side_effect=lambda cfg, msg: response_for(msg)) as model:
            local = self.post({**data, "model_id": "local"})
            doc = self.post(data)
            values = {m["key"]: m["value"] for m in doc["metrics"]}
            self.assertEqual([values[k] for k in ("projects", "risk_projects", "total", "open", "late",
                                                   "blocked", "due_soon", "short_open", "long_open")],
                             [2, 2, 3, 3, 1, 1, 1, 1, 1])
            self.assertEqual(doc["outline"], local["outline"])
            self.assertEqual(doc["brief"], local["brief"])
            self.assertEqual(doc["metrics"], local["metrics"])
            self.assertEqual([p["label"] for p in doc["analysis"]], ["整体研判", "逾期与阻塞", "事件与整改"])
            self.assertEqual(str(doc["outline"]).count("补充超时监控"), 1)
            prompt = model.call_args.args[1][-1]["content"]
            self.assertIn("等待窗口", prompt)
            self.assertIn("补充超时监控", prompt)
            self.assertIn("长期跟踪容量", prompt)
            self.assertNotIn("经办人样例", prompt)
            self.assertNotIn("整改完成 0/2", prompt)
            self.assertIn("整改尚未完成", prompt)
            self.assertTrue(all(part["source"] == "llm" for part in doc["analysis"]))
            single = self.post({**data, "project_id": self.events.pk})
            self.assertNotIn("核对阈值", str(single))
            self.assertNotIn(self.p.name, str(single))
            self.assertIn("长期跟踪容量", str(single))

            def reject_event(cfg, messages):
                response = json.loads(response_for(messages))
                response["B3"] = "已完成 999 项整改"
                return json.dumps(response)

            model.side_effect = reject_event
            mixed = self.post(data)
            self.assertEqual(mixed["generation"]["accepted"], 2)
            self.assertEqual(mixed["generation"]["submitted"], 3)
            self.assertEqual([part["source"] for part in mixed["analysis"]], ["llm", "llm", "records"])
            fallback = mixed["analysis"][2]
            self.assertIn("事件与整改", fallback["label"])
            self.assertIn("站内记录", fallback["label"])
            self.assertIn("补充超时监控", fallback["text"])
            self.assertIn("长期跟踪容量", fallback["text"])
            self.assertNotIn("999", str(mixed["analysis"]))
            self.assertEqual(mixed["outline"], local["outline"])

    def test_handover_prioritizes_required_notes_omits_completed_work_and_keeps_failed_section_evidence(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["handover"])
        self.note.category = "onboarding"
        self.note.save()
        ProjectNote.objects.bulk_create([ProjectNote(author=self.me, project=self.p, title=f"其他经验{i}",
                                                     content="日常记录") for i in range(31)])
        ProjectNote.objects.create(author=self.me, project=self.events, title="外部经验", content="外部材料")
        ProjectNote.objects.create(author=self.me, project=self.p, title="已删经验", content="已删材料",
                                   deleted_at=timezone.now(), pinned=True)
        self.p.risk = "变更窗口待审批"
        self.p.save()
        data = {"scene": "handover", "project_id": self.p.pk}

        def partial(cfg, messages):
            result = json.loads(response_for(messages))
            result["B2"] = "已经完成全部 999 项工作。"
            return json.dumps(result, ensure_ascii=False)

        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=partial
        ) as model:
            local = self.post({**data, "model_id": "local"})
            doc = self.post(data)
        self.assertEqual(doc["mode"], "llm")
        self.assertLess(doc["generation"]["accepted"], doc["generation"]["submitted"])
        self.assertEqual(doc["outline"], local["outline"])
        self.assertIn("变更窗口待审批", str(doc["outline"]))
        self.assertEqual(doc["analysis"][0]["label"], "接手先读")
        self.assertEqual(doc["analysis"][1]["source"], "records")
        self.assertIn("变更窗口待审批", doc["analysis"][1]["text"])
        self.assertEqual(doc["outline"][0]["stages"][0]["items"][0]["title"], self.note.title)
        self.assertEqual(sum("noteId=" in c["route"] for c in doc["citations"]), 30)
        self.assertTrue(any("30 条" in w for w in doc["warnings"]))
        self.assertNotIn("999 项", str(doc))
        for excluded in ("外部经验", "已删经验", self.a.title):
            self.assertNotIn(excluded, str(doc["outline"]))
            self.assertNotIn(excluded, str(model.call_args))

    def test_workbench_overlapping_cards_emit_one_linked_item_with_all_flags(self):
        with clock("2026-01-18"):
            self.plan.block_reason = "等待机房窗口"
            self.plan.sync_state = "failed"
            self.plan.save()
            doc = self.post({"scene": "workbench"})
        self.assertIn("今天到期 1 项", doc["brief"])
        self.assertTrue(doc["outline"][0]["urgent"])
        hits = [(group["title"], stage["title"], item) for group in doc["outline"] for stage in group["stages"]
                for item in stage["items"] if item["title"] == self.plan.title]
        self.assertEqual(len(hits), 1)
        name, stage, item = hits[0]
        self.assertEqual((name, stage, item["owner"]), (self.p.name, self.m.title, self.me.first_name))
        self.assertEqual(item["due_date"], "2026-01-18")
        self.assertEqual(set(item["flags"]), {"今天到期", "阻塞", "Jira 同步异常"})
        self.assertIn(self.plan.block_reason, item["detail"])
        self.assertEqual([r["route"] for r in doc["citations"] if r["title"] == self.plan.title], [item["route"]])
        self.assertEqual("".join(s["text"] for s in doc["sections"]).count(self.plan.title), 1)
        self.assertFalse(WritingReport.objects.exists())

    def test_filtered_outline_and_grounded_brief_never_replace_underlying_tasks(self):
        other = Project.objects.create(name=self.p.name, reporter=self.me)
        second = Milestone.objects.create(project=other, title=self.m.title)
        Todo.objects.create(milestone=second, assignee=self.me, title="仅另一项目命中")
        request = {"scene": "todos", "filters": {"q": "命中", "scope": "mine"}}
        doc = self.post(request)
        self.assertEqual([item["title"] for group in doc["outline"] for stage in group["stages"]
                          for item in stage["items"]], ["仅另一项目命中"])
        self.assertNotIn(self.plan.title, str(doc))
        request["filters"]["q"] = "不存在的事项"
        self.assertEqual(self.post(request)["outline"], [])
        request["filters"]["q"] = ""
        source = self.post(request)
        self.assertEqual(sum(g["title"] == self.p.name for g in source["outline"]), 2)
        WritingPolicy.objects.create(pk=1, enabled_scenes=["todos"])
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=lambda cfg, msg: response_for(msg)
        ) as model:
            doc = self.post(request)
            self.assertIn("根据记录整理工作进展", doc["brief"])
            self.assertEqual(doc["outline"], source["outline"])
            self.assertEqual(doc["brief"], doc["sections"][0]["text"])
            self.assertEqual(doc["generation"]["submitted"], 1)
            model.side_effect = None
            model.return_value = '{"B1":"全部完成，共 999 项。"}'
            invalid = self.post(request)
            self.assertEqual(invalid["mode"], "local")
            self.assertEqual(invalid["outline"], source["outline"])
            self.assertEqual(invalid["brief"], source["brief"])

    def test_period_details_and_word_levels_survive_generated_prose(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=lambda cfg, msg: response_for(msg)
        ):
            doc = self.post(SUMMARY)
        text = doc["sections"][1]["text"]
        self.assertIn("【监控项目】\n根据记录整理工作进展。\n「验收阶段」", text)
        self.assertIn("「项目经验」\n- 排查指南", text)
        self.assertEqual(text.count("根据记录整理工作进展。"), 2)
        self.assertIn("\n- 采集验证 · 已完成", text)
        self.assertIn("\n- 跨年执行 · 进行中 · 截止 2026-01-18", text)
        self.assertIn("【故障处置】\n根据记录整理工作进展。\n「浴室温控样例」", text)
        self.assertIn("监控可见", text)
        self.assertNotIn("仅同事负责", text)
        saved = self.post({"request_id": "structured-word", "document": doc}, REPORTS)
        word = Document(BytesIO(self.client.get(f"{REPORTS}/{saved['id']}/export").content))
        styled = {(p.style.name, p.text) for p in word.paragraphs}
        self.assertIn(("Heading 2", self.p.name), styled)
        self.assertIn(("Heading 3", self.m.title), styled)
        self.assertTrue(any(style == "List Bullet" and line.startswith("采集验证") for style, line in styled))

    def test_knowledge_uses_original_title_and_keeps_commands_and_explicit_warnings(self):
        params = {"scene": "knowledge", "project_id": self.p.pk, "note_id": self.note.pk}
        self.note.content = "先核对窗口。再检查连接。\n注意：切换前确认依赖。\n验证：查看延迟。"
        self.note.save()
        doc = self.post(params)
        self.assertEqual(doc["title"], self.note.title)
        self.assertEqual(doc["sections"][1]["text"], "- 先核对窗口。\n- 再检查连接。")
        self.assertIn("确认依赖", doc["sections"][2]["text"])
        self.assertIn("查看延迟", doc["sections"][3]["text"])
        self.note.content = "核对命令\n~~~sh\n  echo test\n~~~"
        self.note.save()
        self.assertEqual(self.post(params)["sections"][1]["text"], self.note.content)

    def test_brief_prompts_keep_local_totals_out_of_model_text(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["workbench", "analytics"])
        with patch("ops.assistant.llm_config", return_value={"model": "local-test"}), patch(
            "ops.assistant._chat_completion", side_effect=lambda cfg, msg: response_for(msg)
        ) as model:
            for scene in ("workbench", "analytics"):
                with self.subTest(scene=scene):
                    doc = self.post({"scene": scene})
                    self.assertEqual(doc["mode"], "llm")
                    self.assertRegex(doc["brief"], r"\d+ (个|项)")
                    evidence = json.loads(model.call_args.args[1][-1]["content"])["B1"]["依据"]
                    self.assertIn(self.p.name, evidence)
                    self.assertNotIn("正常项目 ，", evidence)
                    self.assertNotIn("我的未完成事项", evidence)
                    self.assertNotIn(self.peer.first_name, evidence)

    def test_dashboard_uses_qualitative_evidence_and_skips_unused_history(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["screen"])
        self.peer_item.end_date = date(2025, 10, 15)
        self.peer_item.save()
        with patch("ops.analytics.monthly_trend") as trend, patch(
            "ops.assistant.llm_config", return_value={"model": "local-test"}
        ), patch("ops.assistant._chat_completion", side_effect=lambda cfg, msg: response_for(msg)) as model:
            doc = self.post({"scene": "screen"})
        trend.assert_not_called()
        payload = model.call_args.args[1][-1]["content"]
        self.assertIn("逾期", payload)
        self.assertNotRegex(payload, r"\d+ 项已逾期")
        self.assertNotRegex(payload, r"待办完成 \d+/\d+")
        self.assertNotIn(self.peer.first_name, payload)
        self.assertIn(self.peer.first_name, str(doc["outline"]))
        self.assertRegex(doc["sections"][2]["text"], r"\d+ 项已逾期")

    def test_regenerating_a_project_period_does_not_repeat_its_own_text(self):
        ProjectSummary.objects.create(project=self.p, start_date=date(2025, 10, 1), end_date=date(2025, 12, 31),
                                      progress="本稿不得循环追加")
        ProjectSummary.objects.create(project=self.p, start_date=date(2025, 10, 1), end_date=date(2025, 10, 31),
                                      progress="十月验收报告")
        draft = self.post({"scene": "progress", "project_id": self.p.pk, **Q4})
        self.assertNotIn("本稿不得循环追加", str(draft))
        self.assertIn("十月验收报告", str(draft))
        report = self.post({"scene": "summary", "project_id": self.p.pk, **Q4})
        self.assertIn("本稿不得循环追加", str(report))

    def test_project_overview_reports_actual_cutoff_and_avoids_future_results(self):
        path = f"/api/projects/{self.p.pk}/summaries/overview"
        with clock("2025-11-12T16:10:00"):
            self.assertEqual(self.client.get(path, Q4).json()["as_of"], "2025-11-12")
            future = {"start_date": "2026-01-01", "end_date": "2026-04-30"}
            self.assertEqual(self.client.get(path, future).status_code, 400)

    def test_style_is_signed_but_does_not_change_the_source_records(self):
        original = self.post(SUMMARY)
        brief = self.post({**SUMMARY, "style": "brief", "section": "results", "action": "shorten", "text": "原文"})
        self.assertEqual(original["digest"][:64], brief["digest"][:64])
        self.assertNotEqual(original["digest"], brief["digest"])
        original["style"] = "brief"
        self.post({"request_id": "other-style", "document": original}, REPORTS, 409)

    def test_offline_invalid_and_sensitive_replies_preserve_source(self):
        self.a.work_notes = {"impact": "联系 staff@example.test 或 13000002005"}
        with clock("2025-11-10"):
            self.a.save()
        with patch("ops.assistant._chat_completion") as model, patch("ops.assistant.llm_config", return_value={"a": 1}):
            self.post(SUMMARY)
            model.assert_not_called()
            WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])
            for bad in ("无结构自由文案", "{}", '{"B1":"假","B1":"重复","suggestions":[]}'):
                model.return_value = bad
                doc = self.post(SUMMARY)
                self.assertEqual(doc["mode"], "local")
                self.assertIn("明年才开始", str(doc["sections"]))
            self.assertNotIn("staff@example.test", str(model.call_args))
            self.assertNotIn("13000002005", str(model.call_args))
            model.side_effect = TimeoutError
            out = self.post({**SUMMARY, "section": "results", "action": "polish", "text": "我的手改"})
            self.assertEqual(out["sections"][1]["text"], "我的手改")
            self.assertEqual(out["generation"]["accepted"], 0)
            self.assertGreater(out["generation"]["submitted"], 0)
            self.assertRegex(out["generation"]["failure_detail"], r"(?:超时|排查编号)")
            self.assertRegex(out["generation"]["failure_detail"], r"排查编号 [0-9a-f]{32}$")
            self.assertNotIn("排查编号", str(out["warnings"]))

    def test_mixed_status_project_uses_pending_guidance_and_keeps_completed_evidence(self):
        lines = {"overview": [], "results": [], "risks": [], "plans": []}
        groups = {Heading("项目甲"): ["- 环境检查 ｜ 已完成", "- 业务核对 ｜ 进行中"],
                  Heading("项目乙"): ["- 资料整理 ｜ 已完成"]}
        doc = format_source({"scene": "summary", "scope": "personal", "title": "个人", "metrics": [],
                             "warnings": [], "suggestions": []}, lines, groups)
        slots, _ = build_slots(doc, groups, "", "")
        payload = json.loads(messages_for(doc, slots, "撰写总结", "简洁", "")[1]["content"])
        self.assertIn("只归纳尚未完成的工作", payload["B1"]["用途"])
        self.assertNotIn("只归纳尚未完成的工作", payload["B2"]["用途"])
        raw = json.dumps({"B1": "业务核对已完成", "B2": "资料整理已完成"})
        self.assertEqual(apply_response(doc, raw, slots, groups), 1)
        result = doc["sections"][1]["text"]
        self.assertIn("环境检查 ｜ 已完成", result)
        self.assertIn("业务核对 ｜ 进行中", result)
        self.assertNotIn("业务核对已完成", result)
        self.assertIn("资料整理已完成", result)

    def test_unsafe_block_is_replaced_without_changing_approved_facts(self):
        lines = {"overview": ["项目甲"], "results": [], "risks": ["阻塞待确认"], "plans": ["下季试运行"]}
        groups = {Heading("项目甲"): ["- 联调推进中 ｜ 进行中"]}
        doc = format_source({"scene": "summary", "scope": "personal", "title": "个人", "metrics": [],
                             "warnings": [], "suggestions": []}, lines, groups)
        slots, limited = build_slots(doc, groups, "", "")
        self.assertFalse(limited)
        raw = json.dumps({"B1": "项目甲进展梳理。", "B2": "已完成联调", "B3": "无风险 999 项",
                          "B4": "已上线", "suggestions": ["建议后续核对窗口。"]})
        self.assertEqual(apply_response(doc, raw, slots, groups), 1)
        self.assertTrue(doc["warnings"])
        self.assertNotIn("999", str(doc))
        self.assertNotIn("已完成", str(doc))
        self.assertIn("下季试运行", str(doc))
        self.assertIn("联调推进中", str(doc))

    def test_generation_outcome_is_signed_and_counts_only_adopted_text(self):
        offline = self.post(SUMMARY)
        self.assertEqual(offline["generation"], {
            "action": "generate", "section": "", "submitted": 0, "accepted": 0, "limited": False,
        })
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])

        def fill(_cfg, messages):
            data = {k: "按当前联调记录推进。" for k in json.loads(messages[-1]["content"]) if k.startswith("B")}
            self.assertGreater(len(data), 1)
            data["B1"] = "凭空增加 999999 项。"
            return json.dumps(data)

        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=fill
        ):
            partial = self.post(SUMMARY)
        self.assertEqual(partial["mode"], "llm")
        self.assertEqual(partial["digest"][:64], offline["digest"][:64])
        usage = partial["generation"]
        self.assertEqual(usage["accepted"], usage["submitted"] - 1)
        self.assertIn("段未通过核对", partial["warnings"][-1])
        self.assertRegex(usage["failure_detail"], r"排查编号 [0-9a-f]{32}$")
        saved = self.post({"request_id": "partial-document", "document": partial}, REPORTS)
        exported = Document(BytesIO(self.client.get(f"{REPORTS}/{saved['id']}/export").content))
        paragraphs = "\n".join(p.text for p in exported.paragraphs)
        self.assertIn("段未通过核对", paragraphs)
        self.assertNotIn("排查编号", paragraphs)
        usage["accepted"] += 1
        self.post({"request_id": "invalid-usage", "document": partial}, REPORTS, 409)

    def test_template_capacity_is_distinct_from_a_complete_model_reply(self):
        doc = {"scene": "summary", "scope": "personal", "warnings": [], "metrics": [], "sections": [
            {"key": "overview", "label": "概览", "text": "进展待确认"},
            {"key": "results", "label": "成果", "text": "甲" * 8001},
        ]}
        slots, limited = build_slots(doc, {}, "", "")
        self.assertTrue(limited)
        self.assertEqual(len(slots), 1)

    def test_settings_shared_by_sre_and_dedicated_admin_and_stale_writes(self):
        self.assertEqual(self.client.get(SETTINGS).status_code, 200)
        data = self.client.get(SETTINGS).json()
        self.assertFalse(any(it["enabled"] for it in data["scenes"] + data["schedules"]))
        data["schedules"][0]["enabled"] = True
        change = {"version": 0, "enabled_scenes": ["todos"], "schedules": data["schedules"]}
        saved = self.post(change, SETTINGS)
        self.assertTrue(saved["schedules"][0]["enabled"])
        self.assertEqual([row["key"] for row in saved["scenes"] if row["enabled"]], ["todos"])
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(SETTINGS).json(), saved)
        self.post(change, SETTINGS, 409)
        change["schedules"][0]["time"] = "26:00"
        self.post({**change, "version": 1}, SETTINGS, 400)
        self.post({"version": 1, "enabled_scenes": [], "schedules": saved["schedules"]}, SETTINGS)

    def test_writing_settings_deny_member_pending_and_retired_roles(self):
        for role in ("member", "pending", "leader", "admin"):
            with self.subTest(role=role):
                self.client.force_login(Person.objects.create(username="other-" + role, role=role))
                self.assertEqual(self.client.get(SETTINGS).status_code, 403)
                self.post({"version": 0}, SETTINGS, 403)
        self.assertFalse(WritingPolicy.objects.exists())

    def test_demotion_during_settings_load_hides_schedules(self):
        def demote():
            Person.objects.filter(pk=self.me.pk).update(role="member")
            return WritingPolicy(pk=1, version=0)

        with patch("ops.writing.policy_snapshot", side_effect=demote):
            result = self.client.get(SETTINGS)
        self.assertEqual(result.status_code, 403)
        self.assertNotIn("schedules", result.json())

    def test_section_rewrite_preserves_all_groups_and_rejects_unapproved_claims(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])

        def fill(_cfg, messages):
            inputs = json.loads(messages[-1]["content"])
            self.assertGreater(len(inputs), 2)
            self.assertIn("待改原文", inputs)
            return json.dumps({k: "按当前联调记录推进。" for k in inputs if k.startswith("B")})

        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=fill
        ):
            doc = self.post({**SUMMARY, "section": "results", "text": "请润色现有记录", "action": "polish"})
        self.assertEqual(doc["mode"], "llm")
        self.assertEqual(doc["suggestions"], [])
        self.assertEqual(doc["generation"]["section"], "results")
        self.assertEqual(doc["generation"]["action"], "polish")
        self.assertEqual(doc["generation"]["accepted"], doc["generation"]["submitted"])
        self.assertIn("监控项目", doc["sections"][1]["text"])
        self.assertIn("故障处置", doc["sections"][1]["text"])
        for text in ("已完成上线", "验收通过", "由小王负责实施", "改为 999 项", "明天上线", "没有任何风险",
                     "正文\n增补内容", "负责人为小王", "预计如期完成", "已推送", "进度延期", "达到部署里程碑"):
            with self.subTest(text=text), self.assertRaises(Problem):
                validate_block(text, "还需核对 8 项，正在联调", 1200, pending=True)
        # Source-grounded entity/version/port numbers and sanitized placeholders are allowed!
        self.assertEqual(
            validate_block("MySQL 8.0 升级中，修复 502 告警并保留 [已脱敏地址]", "MySQL 8.0 升级 502 [已脱敏地址] 进行中", 1200, pending=True),
            "MySQL 8.0 升级中，修复 502 告警并保留 [已脱敏地址]",
        )

    def test_meeting_without_decisions_keeps_ordinary_tasks_out_of_the_model(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["conclusion"])
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion"
        ) as model:
            doc = self.post({"scene": "conclusion", "meeting_id": self.mtg.pk})
        model.assert_not_called()
        self.assertEqual(doc["generation"]["submitted"], 0)
        self.assertIn("暂无已记录的结论", str(doc["warnings"]))
        self.assertIn("普通待办（非会议决议）", str(doc["outline"]))

    def test_meeting_actions_and_revision_boundaries(self):
        from .read import meeting_detail
        conclusion = Conclusion.objects.create(meeting=self.mtg, project=self.p, text="保留回退窗口")
        ConclusionLink.objects.create(conclusion=conclusion, source="todo", task_id=self.risk.pk)
        doc = self.post({"scene": "conclusion", "meeting_id": self.mtg.pk, "project_id": self.p.pk})
        actions = " ".join(doc["confirmed_actions"])
        for value in ("保留回退窗口", self.risk.title, self.me.first_name, str(self.risk.end_date)):
            self.assertIn(value, actions)
        self.assertNotIn("仅同事负责", actions)
        groups = doc["outline"][0]["stages"]
        self.assertEqual(sum(item["title"] == self.risk.title for g in groups for item in g["items"]), 1)
        self.assertEqual(next(g for g in groups if g["title"] == "已记录结论")["items"][0]["title"], conclusion.text)
        ordinary = next(item for g in groups for item in g["items"] if item["title"] == "仅同事负责")
        self.assertIn("普通待办（非会议决议）", ordinary["flags"])
        self.mtg.agenda.append({"project_id": self.events.pk, "minutes": 5})
        self.mtg.snapshot = meeting_detail(self.mtg, include_execution=False)
        self.mtg.status = "ended"
        self.mtg.save()
        Milestone.objects.filter(pk=self.m.pk).update(title="会后修改的阶段")
        ProjectEvent.objects.filter(pk=self.ev.pk).update(title="会后修改的事件")
        MinutesRevision.objects.create(meeting=self.mtg, edition="km", revision=2,
            sections=[{"heading": "会议结论", "lines": ["新修订的安排"]}])
        params = {"scene": "minutes", "meeting_id": self.mtg.pk, "edition": "km"}
        first, revised = self.post({**params, "revision": 1}), self.post(params)
        execution = self.post({**params, "edition": "execution"})
        self.assertIn("【监控项目】\n「验收阶段」", first["sections"][1]["text"])
        self.assertIn("「浴室温控样例」", first["sections"][1]["text"])
        self.assertIn("短期方案　测试告警", first["sections"][3]["text"])
        self.assertNotIn("短期方案　测试告警", str(execution))
        self.assertIn("「验收阶段」", execution["sections"][3]["text"])
        self.assertIn("「浴室温控样例」\n- 长期 · 告警观察", execution["sections"][3]["text"])
        self.assertIn(" ｜ 演示成员甲", execution["sections"][3]["text"])
        self.assertNotIn("会后修改", str([execution, first]))
        self.assertIn("保留回退窗口", first["sections"][3]["text"])
        self.assertNotIn("新修订的安排", str(first))
        self.assertIn("新修订的安排", revised["sections"][3]["text"])
        self.assertNotIn("保留回退窗口", str(revised))
        self.post({**params, "revision": 9}, code=404)

    def test_source_changed_during_generation_and_personal_scope_cannot_expand(self):
        self.post({"scene": "todos", "scope": "personal", "filters": {"scope": "all"}}, code=400)
        self.post({"scene": "todos", "filters": {"unknown": "1"}}, code=400)
        WritingPolicy.objects.create(pk=1, enabled_scenes=["todos"])

        def edit(_cfg, messages):
            self.plan.title = "已换任务名称"
            self.plan.save()
            return response_for(messages)

        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=edit
        ):
            res = self.post({"scene": "todos"}, code=200)
            self.assertTrue(res.get("stale_during_generation"))
            self.assertEqual(res["mode"], "llm")

    def test_combined_history_keeps_legacy_reports_and_private_quarters_separate(self):
        path = REPORTS + "?include_quarterly=1"
        old = self.post({"request_id": "old-quarter", "document": self.post(SUMMARY)}, REPORTS)
        personal = QuarterlySummary.objects.create(
            owner=self.me, year=2025, quarter=4, changes={"overview": "仅本人可见的正文"}
        )
        original = self.client.get(REPORTS).json()
        self.assertEqual(len(original), 1)
        cards = self.client.get(path).json()
        self.assertEqual(cards[:-1], original)
        self.assertEqual(cards[0]["id"], old["id"])
        self.assertEqual(cards[-1]["source"], "quarterly")
        self.assertEqual(cards[-1]["scope"], "personal")
        self.assertEqual((cards[-1]["year"], cards[-1]["quarter"]), (2025, 4))
        self.assertNotIn("id", cards[-1])
        self.assertNotIn("正文", str(cards))
        self.assertNotIn("changes", cards[-1])
        self.assertNotIn("document", cards[-1])
        self.assertNotIn("严禁引用他人私稿", str(cards))
        self.assertEqual(self.client.get(REPORTS).json(), original)
        personal.refresh_from_db()
        self.assertEqual(personal.changes["overview"], "仅本人可见的正文")
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(path).json(), [])
        self.client.force_login(self.peer)
        self.assertEqual(len(self.client.get(path).json()), 1)
        self.assertEqual(self.client.get(f"{REPORTS}/{old['id']}").status_code, 404)

    def test_combined_history_follows_project_and_team_access(self):
        path = REPORTS + "?include_quarterly=1"
        self.post({"request_id": "team", "document": self.post({**SUMMARY, "scope": "team"})}, REPORTS)
        QuarterlySummary.objects.create(project=self.p, year=2025, quarter=2, edition=2, final=True)
        QuarterlySummary.objects.create(project=self.events, year=2025, quarter=4)
        self.assertEqual(len(self.client.get(path).json()), 3)
        self.client.force_login(self.peer)

        def shared():
            return [card for card in self.client.get(path).json() if card["scope"] == "project"]

        self.assertEqual(len(shared()), 1)
        entry = shared()[0]
        self.assertEqual((entry["project_id"], entry["status"], entry["edition"]), (self.p.pk, "final", 2))
        self.assertIn(self.p.name, entry["title"])
        self.assertNotIn("team", str(self.client.get(path).json()))
        self.p.followers.remove(self.peer)
        self.assertEqual(shared(), [])
        self.client.force_login(self.admin)
        self.assertEqual(len(shared()), 2)
        Project.all_objects.filter(pk=self.p.pk).update(deleted_at=timezone.now())
        self.assertEqual([row["project_id"] for row in shared()], [self.events.pk])
        self.me.role = "member"
        self.me.save(update_fields=["role"])
        self.client.force_login(self.me)
        self.assertNotIn("team", str(self.client.get(path).json()))

    def test_combined_history_is_read_only_and_does_not_accept_identity(self):
        path = REPORTS + "?include_quarterly=1"
        self.assertIn("no-store", self.client.get(path)["Cache-Control"])
        for url in (path + "&user_id=1", path + "&include_quarterly=1", REPORTS + "?include_quarterly=2",
                    REPORTS + "/1?include_quarterly=1"):
            self.assertEqual(self.client.get(url).status_code, 400)
        self.post({}, path, 400)
        self.client.logout()
        self.assertEqual(self.client.get(path).status_code, 401)

    def test_digest_request_replay_revision_word_and_private_history(self):
        doc = self.post(SUMMARY)
        doc["sections"][1]["text"] = "个人复核版"
        body = {"request_id": "pc-1", "document": doc}
        first = self.post(body, REPORTS)
        self.assertFalse(first["stale"])
        self.assertEqual(first["id"], self.post(body, REPORTS)["id"])
        self.assertEqual(WritingReport.objects.count(), 1)
        url = f"{REPORTS}/{first['id']}"
        copy = deepcopy(body)
        copy["document"]["sections"][1]["text"] = "重复请求改稿"
        self.post(copy, REPORTS, 409)
        copy["document"]["project_rows"][0]["open"] = 999
        self.post({**copy, "request_id": "pc-2"}, REPORTS, 409)
        final = self.post({"version": 1, "action": "finalize"}, url)
        self.assertEqual(final["status"], "final")
        self.post({"version": 1, "action": "finalize"}, url, 409)
        revision = self.post({"version": 2, "action": "revise"}, url)
        self.assertNotEqual(first["id"], revision["id"])
        self.assertEqual(self.client.get(url).json()["status"], "final")
        cards = self.client.get(REPORTS).json()
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["title"], doc["title"])
        self.assertNotIn("document", cards[0])
        saved = Document(BytesIO(self.client.get(url + "/export").content))
        self.assertIn("个人复核版", [p.text for p in saved.paragraphs])
        self.assertTrue(saved.tables)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(REPORTS).json(), [])
        self.assertEqual(self.client.get(url + "/export").status_code, 404)

    def test_project_access_schedule_and_edited_source(self):
        self.client.force_login(self.peer)
        self.post({**SUMMARY, "scope": "team"}, code=403)
        self.post({**SUMMARY, "username": self.me.username}, code=400)
        doc = self.post({**SUMMARY, "scope": "project", "project_id": self.p.pk})
        item = self.post({"request_id": "p", "document": doc}, REPORTS)
        route = f"{REPORTS}/{item['id']}"
        with clock("2025-12-25"):
            Todo.objects.create(title="新来源", assignee=self.peer, milestone=self.m)
        self.assertTrue(self.client.get(route).json()["stale"])
        self.post({"action": "finalize", "version": 1}, route, 409)
        self.p.followers.remove(self.peer)
        self.assertEqual(self.client.get(route).status_code, 404)
        self.assertEqual(self.client.get(REPORTS).json(), [])
        self.assertEqual(self.client.get(route + "/export").status_code, 404)

    def test_automatic_generation_once_only_and_multiple_work_periods(self):
        stop = Event()
        policy = WritingPolicy.objects.create(pk=1, schedules={
            name: {"enabled": True, "time": "08:00"} for name in ("daily", "monthly", "quarterly", "yearly")
        })
        with clock("2025-12-31T18:00:00"):
            writing_jobs.run_due(stop)
            jobs = WritingReport.objects.filter(owner=self.me, status="draft")
            self.assertTrue(jobs.filter(scene="workbench").exists())
            self.assertEqual({r.document["period"] for r in jobs}, {"day", "month", "quarter", "year"})
            count = WritingReport.objects.count()
            writing_jobs.run_due(stop)
            self.assertEqual(WritingReport.objects.count(), count)
            self.assertFalse(WritingReport.objects.filter(status="building").exists())
        self.assertIn("daily", policy.schedules)

    def test_before_after_meeting_and_remediation_use_actual_transitions(self):
        from .read import meeting_detail
        stop = Event()
        schedules = {k: {"enabled": True, "time": "08:00"} for k in
                     ("before_meeting", "after_meeting", "after_remediation")}
        with clock("2025-12-30T21:30"):
            self.mtg.scheduled_at = timezone.now() + timedelta(hours=14)
            self.mtg.save()
            WritingPolicy.objects.create(pk=1, schedules=schedules)
        with clock("2025-12-31T09:00"):
            writing_jobs.run_due(stop)
            self.assertEqual(WritingReport.objects.get().scene, "agenda")
            self.mtg.snapshot = meeting_detail(self.mtg, include_execution=False)
            self.mtg.status = "ended"
            self.mtg.ended_at = timezone.now()
            self.mtg.save()
        with clock("2026-01-01T08:00"):
            writing_jobs.run_due(stop)
            self.assertTrue(WritingReport.objects.filter(scene="minutes", status="draft").exists())
            self.assertTrue(WritingReport.objects.filter(scene="event", status="draft").exists())
            self.task.title = "完成后更正标题"
            self.task.save()
            writing_jobs.run_due(stop)
            self.assertEqual(WritingReport.objects.count(), 3)
            self.task.done = False
            self.task.save()
            self.task.done = True
            self.task.save()
            writing_jobs.run_due(stop)
            self.assertEqual(WritingReport.objects.filter(scene="event").count(), 2)

    def test_weekly_draft_cutoff_and_disabled_schedule(self):
        with clock("2025-12-26T17:00"):
            writing_jobs.run_due(Event())
            self.assertFalse(WritingReport.objects.exists())
            policy = WritingPolicy.objects.create(pk=1, schedules={"weekly": {"enabled": True, "time": "17:01"}})
            writing_jobs.run_due(Event())
            self.assertFalse(WritingReport.objects.exists())
        with clock("2025-12-26T17:02"):
            writing_jobs.run_due(Event())
            draft = WritingReport.objects.get(owner=self.me, scene="summary", scope="personal")
            self.assertEqual(draft.document["end_date"], "2025-12-28")
            self.assertEqual(draft.document["as_of"], "2025-12-26")
            policy.schedules["weekly"]["enabled"] = False
            policy.save()
        with clock("2026-01-02T17:02"):
            count = WritingReport.objects.count()
            writing_jobs.run_due(Event())
            self.assertEqual(WritingReport.objects.count(), count)

    def test_todo_work_results_summary_copied_to_meeting(self):
        data = {"version": self.plan.version, "outcome": "交付记录", "impact": "效果", "next_steps": "次月跟踪"}
        res = self.client.patch(f"/api/todos/{self.plan.pk}", data, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["outcome"], data["outcome"])
        summary = self.post({**Q4, "plans": "后续验证"}, f"/api/projects/{self.p.pk}/summaries", 201)
        from .summaries import copy_to_meeting
        copy_to_meeting(self.mtg, [summary["id"]])
        self.assertEqual(CopiedReport.objects.get(meeting=self.mtg).plans, "后续验证")
        self.assertEqual(ProjectSummary.objects.get().plans, "后续验证")
        # Raised 5000-char limit on ProjectSummary fields
        long_res = self.post({**Q4, "start_date": "2025-11-01", "end_date": "2025-11-30", "progress": "甲" * 4500},
                             f"/api/projects/{self.p.pk}/summaries", 201)
        self.assertEqual(len(long_res["progress"]), 4500)

    def test_single_section_shorten_replaces_instead_of_prepending(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion",
            return_value=json.dumps({"B1": "核心风险为跨年执行等待窗口确认。"}, ensure_ascii=False),
        ):
            doc = self.post({
                **SUMMARY, "layout": "projects", "section": "risks", "action": "shorten",
                "text": "这是一段很长的原有风险描述，包含大量重复细节需要精简。",
            })
        self.assertEqual(doc["mode"], "llm")
        self.assertEqual(doc["sections"][2]["text"], "核心风险为跨年执行等待窗口确认。")
        self.assertNotIn("大量重复细节", doc["sections"][2]["text"])

    def test_knowledge_cross_project_fusion_keeps_selection_and_rejects_unavailable_notes(self):
        other = ProjectNote.objects.create(
            author=self.peer, project=self.events, title="核对时间", content="检查采集时间",
        )
        unselected = ProjectNote.objects.create(
            author=self.me, project=self.events, title="无关经验", content="未选择的正文",
        )
        choice = {"scene": "knowledge", "note_ids": [other.pk, self.note.pk]}
        with patch("ops.assistant._chat_completion") as model:
            doc = self.post(choice)
            self.assertEqual(len(doc["citations"]), 2)
            self.assertIn(other.title, str(doc["citations"][0]))
            self.assertIn(self.note.title, str(doc["citations"][1]))
            self.assertNotIn(unselected.content, str(doc))
            self.post({**choice, "project_id": self.p.pk}, code=404)
            other.deleted_at = timezone.now()
            other.save(update_fields=["deleted_at"])
            self.post(choice, code=404)
            model.assert_not_called()

    def test_knowledge_four_section_sop_draft_override_and_multi_note_fusion(self):
        second = ProjectNote.objects.create(
            author=self.me, project=self.p, title="MySQL 8.0 升级",
            content="1. 备份端口 3306 数据\n2. 修复 502 错误\n注意：避开高峰期\n验证：检查主从延迟",
        )
        WritingPolicy.objects.create(pk=1, enabled_scenes=["knowledge"])
        sop = {
            "B1": "用于 MySQL 8.0 升级与端口 3306 检查。",
            "B2": "1. 执行 `mysqldump` 备份 3306\n2. 处理 502 告警",
            "B3": "- 避开业务高峰期",
            "B4": "- 验证主从延迟恢复正常",
            "suggestions": [],
        }
        with patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", return_value=json.dumps(sop, ensure_ascii=False),
        ) as model:
            # Multi-note fusion
            fused = self.post({"scene": "knowledge", "note_ids": [self.note.pk, second.pk]})
            self.assertEqual(fused["mode"], "llm")
            self.assertEqual(len(fused["citations"]), 2)
            self.assertIn("3306", fused["sections"][1]["text"])
            # Unsaved draft override
            draft_doc = self.post({
                "scene": "knowledge", "draft_title": "新草稿 SOP",
                "draft_content": "MySQL 8.0 端口 3306 升级并解决 502 告警，避开高峰期，检查延迟",
            })
            self.assertEqual(draft_doc["mode"], "llm")
            self.assertIn("新草稿 SOP", str(model.call_args))

    def test_push_scene_uses_real_context_and_supports_unsaved_draft(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["push"])

        def push_reply(_cfg, messages):
            slots = json.loads(messages[1]["content"])
            data = {}
            for k, v in slots.items():
                if v["段落"] == "提醒正文":
                    data[k] = "请各项目负责人于 2025-12-31 前完成项目总结填写。"
                else:
                    data[k] = "提醒事项截至 2025-12-31。"
            data["suggestions"] = []
            return json.dumps(data, ensure_ascii=False)

        with clock("2025-12-31T10:00:00"), patch("ops.assistant.llm_config", return_value={"model": "mock"}), patch(
            "ops.assistant._chat_completion", side_effect=push_reply,
        ) as model:
            doc = self.post({"scene": "push", "rule_id": self.rule.pk})
            self.assertEqual(doc["mode"], "llm")
            self.assertIn("2025-12-31", doc["sections"][1]["text"])
            self.assertIn("监控项目", str(model.call_args))
            # Unsaved push draft without rule_id
            draft_doc = self.post({"scene": "push", "draft_name": "新提醒", "draft_message": "请在 2025-12-31 前填报"})
            self.assertEqual(draft_doc["mode"], "llm")

    def test_report_delete_convert_revise_sequence_and_style_inplace(self):
        doc = self.post({**SUMMARY, "layout": "projects"})
        saved = self.post({"request_id": "edit-flow", "document": doc}, REPORTS)
        self.assertTrue(saved.get("preview"))
        url = f"{REPORTS}/{saved['id']}"
        # Switch style in place without 409
        brief_doc = self.post({**SUMMARY, "layout": "projects", "style": "brief"})
        updated = self.post({"version": saved["version"], "action": "save", "document": brief_doc}, url)
        self.assertEqual(updated["document"]["style"], "brief")
        # Finalize -> revise 1 -> finalize revise 1 -> revise 2 gets new draft
        fin = self.post({"version": updated["version"], "action": "finalize"}, url)
        rev1 = self.post({"version": fin["version"], "action": "revise"}, url)
        self.assertEqual(rev1["status"], "draft")
        self.post({"version": rev1["version"], "action": "finalize"}, f"{REPORTS}/{rev1['id']}")
        rev2 = self.post({"version": fin["version"], "action": "revise"}, url)
        self.assertNotEqual(rev2["id"], rev1["id"])
        self.assertEqual(rev2["status"], "draft")
        # Delete draft
        deleted = self.post({"version": rev2["version"], "action": "delete"}, f"{REPORTS}/{rev2['id']}")
        self.assertTrue(deleted["deleted"])
        self.assertEqual(self.client.get(f"{REPORTS}/{rev2['id']}").status_code, 404)
        # Convert auto draft to editable summary
        auto = WritingReport.objects.create(
            owner=self.me, request_id="auto:daily:test", request_hash="abc",
            scope="personal", scene="workbench", status="draft", document=self.post({"scene": "workbench"}),
        )
        converted = self.post({"version": auto.version, "action": "convert"}, f"{REPORTS}/{auto.pk}")
        self.assertEqual(converted["scene"], "summary")
        self.assertEqual(converted["status"], "draft")

    def test_report_derivation_scopes_user_and_source(self):
        for action, status, params in (("revise", "final", SUMMARY), ("convert", "draft", {"scene": "workbench"})):
            with self.subTest(action=action):
                doc = self.post(params)
                source = WritingReport.objects.create(
                    owner=self.me, request_id=f"manual:{action}", request_hash="abc", scope="personal",
                    scene=params["scene"], status=status, document=doc,
                )
                base = f"{action}:{source.pk}"
                for owner, key in ((self.peer, base), (self.me, f"{base}2")):
                    WritingReport.objects.create(
                        owner=owner, request_id=key, request_hash="abc", scope="personal", scene="summary",
                        status="draft", document=doc,
                    )
                url, data = f"{REPORTS}/{source.pk}", {"version": source.version, "action": action}
                created = self.post(data, url)
                row = WritingReport.objects.get(pk=created["id"])
                self.assertEqual((row.owner_id, row.request_id), (self.me.pk, base))
                if action == "revise":
                    self.assertEqual(self.post(data, url)["id"], row.pk)

    def test_report_derivation_sequence_survives_historical_gaps(self):
        for action, status, params in (("revise", "final", SUMMARY), ("convert", "draft", {"scene": "workbench"})):
            with self.subTest(action=action):
                source = WritingReport.objects.create(
                    owner=self.me, request_id=f"manual:{action}", request_hash="abc", scope="personal",
                    scene=params["scene"], status=status, document=self.post(params),
                )
                base = f"{action}:{source.pk}"
                # A previously overcounted request can leave :2 missing while :3 is still reserved.
                for key in (base, f"{base}:3"):
                    WritingReport.objects.create(
                        owner=self.me, request_id=key, scope="personal", scene="summary", status="deleted",
                    )
                created = self.post({"version": source.version, "action": action}, f"{REPORTS}/{source.pk}")
                self.assertEqual(WritingReport.objects.get(pk=created["id"]).request_id, f"{base}:4")

    def test_writing_jobs_retry_limit_projects_layout_and_independent_cursor(self):
        stop = Event()
        # 1. Retry limit prevents 5-minute infinite retry storm
        with clock("2025-12-26T17:10"):
            WritingPolicy.objects.create(pk=1, schedules={
                "weekly": {"enabled": True, "time": "17:00", "enabled_since": "2025-12-26T16:00:00+08:00"},
            })
            with patch("ops.writing_jobs.generate_document", side_effect=RuntimeError("boom")):
                writing_jobs.run_due(stop)
                row = WritingReport.objects.get(owner=self.me, scope="personal")
                self.assertEqual(row.status, "building")
                self.assertEqual(row.document["_retries"], 1)
                # Immediate re-run respects backoff
                writing_jobs.run_due(stop)
                row.refresh_from_db()
                self.assertEqual(row.document["_retries"], 1)
        with clock("2025-12-26T17:30"):
            with patch("ops.writing_jobs.generate_document", side_effect=RuntimeError("boom")):
                writing_jobs.run_due(stop)
                row.refresh_from_db()
                self.assertEqual(row.status, "failed")
                self.assertEqual(row.document["_retries"], 2)
        # 2. Failed row is never re-claimed even hours later
        with clock("2025-12-26T20:00"):
            with patch("ops.writing_jobs.generate_document") as gen:
                writing_jobs.run_due(stop)
                gen.assert_not_called()
        # 3. Normal scheduled weekly uses layout="projects"
        WritingReport.objects.all().delete()
        with clock("2025-12-26T17:10"):
            writing_jobs.run_due(stop)
            weekly = WritingReport.objects.get(owner=self.me, scope="personal", status="draft")
            self.assertEqual(weekly.document.get("layout"), "projects")


class ConcurrentWritingTests(TransactionTestCase):
    def setUp(self):
        self.user = Person.objects.create(username="joint", role="sre")
        self.clients = [Client(), Client()]
        for client in self.clients:
            client.force_login(self.user)
        self.p = Project.objects.create(name="测试", reporter=self.user)
        self.m = Milestone.objects.create(title="里程碑", project=self.p)
        Todo.objects.create(title="样例", milestone=self.m, assignee=self.user)
        today = timezone.localdate().isoformat()
        self.payload = {"scene": "summary", "start_date": today, "end_date": today}

    def concurrent_post(self, path, data):
        barrier = Barrier(2)

        def call(client):
            try:
                barrier.wait(timeout=10)
                return client.post(path, data, content_type="application/json")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(call, self.clients))

    def test_duplicate_create_and_finalization_have_one_result(self):
        doc = self.clients[0].post(GENERATE, self.payload, content_type="application/json").json()
        res = self.concurrent_post(REPORTS, {"document": doc, "request_id": "parallel"})
        self.assertEqual([r.status_code for r in res], [200, 200])
        self.assertEqual(WritingReport.objects.count(), 1)
        route = f"{REPORTS}/{res[0].json()['id']}"
        res = self.concurrent_post(route, {"action": "finalize", "version": 1})
        self.assertEqual(sorted(r.status_code for r in res), [200, 409])
        self.assertEqual(WritingReport.objects.filter(status="final").count(), 1)

    def test_model_outside_transactions_and_revocation_blocks_response(self):
        WritingPolicy.objects.create(pk=1, enabled_scenes=["summary"])

        def revoke(cfg, messages):
            self.assertFalse(connection.in_atomic_block)
            self.p.reporter = Person.objects.create(username="change")
            self.p.save()
            return response_for(messages)

        with patch("ops.assistant.llm_config", return_value={"enabled": True}), patch(
            "ops.assistant._chat_completion", side_effect=revoke
        ) as called:
            result = self.clients[0].post(GENERATE, {**self.payload, "project_id": self.p.pk, "scope": "project"},
                                          content_type="application/json")
            self.assertEqual(result.status_code, 403)
            called.assert_called_once()
