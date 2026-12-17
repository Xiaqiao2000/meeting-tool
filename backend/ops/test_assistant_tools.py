"""Exercise the public read-only assistant tool contract with synthetic data."""
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import assistant_knowledge as knowledge, assistant_reports, assistant_tools as tools, assistant_workload, writing_sources
from .models import (EventRemediation, Incident, Meeting, Milestone, MinutesRevision, Person, Project, ProjectEvent,
                     ProjectGroup, ProjectNote, ProjectNoteMetadata, RemediationTask, Todo)


class AssistantToolContractTests(SimpleTestCase):
    def setUp(self):
        self.user = Person(pk=71, username="member", first_name="演练成员")

    def test_personal_summary_reuses_material_rows_and_keeps_real_work_fields(self):
        day = timezone.localdate().isoformat()
        common = dict(projects=[{"name": "演练项目", "id": 11}], work={}, incident="", milestone="",
                      milestone_id=None, event_key=None, start_date=None, due_date=None,
                      source="普通待办", reopened=False, late=False, block="", day=day, created_date=day)
        records = [
            {**common, "id": "todo-1", "kind": "task", "title": "演练核对", "status": "已完成",
             "work": {"outcome": "蓝雀演练通过"}, "milestone_id": 15},
            {**common, "id": "todo-2", "kind": "open", "title": "演练交接", "status": "进行中",
             "block": "等待演练确认", "milestone_id": 15},
            {**common, "id": "note-3", "kind": "note", "source": "项目经验", "title": "发布经验", "status": "已发布"},
            {**common, "id": "todo-4", "kind": "future", "start_date": day, "title": "后续排期", "status": "已排期"},
        ]
        tool = "get_personal_work_summary_material"
        # Exercise the real material formatter without opening its transaction for simulated rows.
        with (patch.object(writing_sources, "material", writing_sources.material.__wrapped__),
              patch.object(writing_sources, "quarterly_rows", return_value=(records, [], {})) as source):
            report = tools.execute_tool(self.user, tool, {"date_range": "today"})
            for text in ("演练核对", "蓝雀演练通过", "等待演练确认", "发布经验"):
                self.assertIn(text, report["facts"])
            concise = tools.execute_tool(self.user, tool, {}, state=report["state_patch"])
            self.assertEqual(concise["facts"], report["facts"])
            done = tools.execute_tool(self.user, tool, {"status_filter": "done"}, state=concise["state_patch"])
            pending = tools.execute_tool(self.user, tool, {"status_filter": "pending"}, state=done["state_patch"])
            self.assertEqual(source.call_count, 4)
            for call in source.call_args_list:
                self.assertEqual(call.kwargs["person_id"], self.user.pk)
                self.assertEqual(call.args[0].start.isoformat(), day)
                self.assertEqual(call.args[0].end.isoformat(), day)
        self.assertEqual((done["count"], pending["count"]), (1, 1))
        self.assertEqual(report["stats"]["by_kind"], {"todo": 2, "remediation": 0, "note": 1, "future": 1})
        self.assertEqual((done["stats"]["start_date"], done["stats"]["end_date"]), (day, day))
        self.assertEqual((done["stats"]["matched_total"], done["stats"]["status_filter"]), (1, "done"))
        self.assertEqual(done["stats"]["by_status"], {"done": 1, "pending": 0, "overdue": 0, "blocked": 0})
        self.assertEqual(pending["stats"]["by_status"], {"done": 0, "pending": 1, "overdue": 0, "blocked": 1})
        self.assertIn("蓝雀演练通过", done["facts"])
        for excluded in ("演练交接", "等待演练确认", "发布经验", "后续排期"):
            self.assertNotIn(excluded, str(done))
        self.assertIn("等待演练确认", pending["facts"])
        for excluded in ("蓝雀演练通过", "后续排期", "发布经验"):
            self.assertNotIn(excluded, str(pending))

    def test_task_counts_use_the_whole_filtered_set_and_exclude_completed_blockers(self):
        today = timezone.localdate()
        common = dict(project_id=3, project_ids=[3], project_name="演练", milestone_id=21,
                      title="例行核查", block_reason="", item_kind="todo", status="open",
                      jira_key="", overdue=True, end_date=(today - timedelta(days=1)).isoformat())
        rows = [{**common, "id": i} for i in range(1, 7)]
        rows += [{**common, "id": 7, "item_kind": "short_remediation", "event_id": 15, "block_reason": "待核对"},
                 {**common, "id": 8, "status": "done", "overdue": False, "block_reason": "已解除"}]
        with patch.object(assistant_workload, "items_for", return_value=rows) as read:
            result = tools.execute_tool(self.user, "query_tasks", {"scope": "mine", "status": "overdue"})
            read.assert_called_once()
        stats = result["stats"]
        self.assertEqual((stats["matched_total"], stats["displayed_count"]), (7, 5))
        self.assertEqual(stats["by_status"], {"pending": 7, "done": 0, "blocked": 1, "overdue": 7})
        self.assertEqual(stats["overdue_by_kind"], {"todo": 6, "remediation": 1})
        self.assertEqual(stats["by_kind"], stats["overdue_by_kind"])
        with patch.object(assistant_workload, "items_for", return_value=[rows[-1]]):
            done = tools.execute_tool(self.user, "query_tasks", {"scope": "mine", "status": "done"})
        self.assertEqual(done["stats"]["by_status"], {"pending": 0, "done": 1, "blocked": 0, "overdue": 0})

    def test_note_focus_is_explicit_and_old_flags_never_drop_handling_or_body(self):
        schema = tools.TOOL_SPECS["read_notes"]["parameters"]["properties"]
        self.assertNotIn("focus_related_only", schema)
        self.assertNotIn("include_related", schema)
        self.assertEqual(set(schema["focus"]["enum"]), {"overview", "handling", "body", "pending"})
        for key in ("focus_related_only", "include_related"):
            self.assertTrue(tools.validate_tool_call("read_notes", {key: "false"})[2])
        project = Project(pk=9, name="演练项目", reporter=self.user)
        note = ProjectNote(pk=5, project=project, title="网关超时排障", content="建议扩容。", author=self.user)
        event = ProjectEvent(pk=6, project=project, title="网关中断",
                             incident=Incident(pk=22, reason="连接占满", handle_process="切换备用连接池"))
        state = {"list_ids": [3, 5], "selected_notes": [5]}
        with (patch.object(knowledge, "note_rows") as read,
              patch.object(knowledge, "source_details", return_value=([event], [], [])) as source):
            read.return_value.filter.return_value.prefetch_related.return_value = [note]
            for tool, args, first in (
                ("read_notes", {"focus": "handling"}, "关联事件实际处理过程"),
                ("read_notes", {"include_related": False}, "经验正文"),
                ("read_notes", {"focus_related_only": True}, "关联未完成工作"),
                ("related", {"index": 2}, "关联未完成工作"),
            ):
                with self.subTest(tool=tool, args=args):
                    source.reset_mock()
                    result = tools.execute_tool(self.user, tool, args, state=state)
                    source.assert_called_once()
                    self.assertEqual(result["count"], 1)
                    details = result["stats"]["notes"][0]
                    self.assertEqual((details["ref_index"], details["handling_records"], details["pending_tasks"]),
                                     (2, 1, 0))
                    self.assertTrue(result["facts"].splitlines()[1].startswith("【" + first))
                    for key in ("summary", "facts"):
                        for text in ("切换备用连接池", "建议扩容", "连接占满", "未完成工作】共 0 项"):
                            self.assertIn(text, result[key])
                    self.assertEqual(result["state_patch"]["list_ids"], [3, 5])
                    self.assertEqual(result["state_patch"]["selected_notes"], [5])

    def test_missing_invalid_and_mixed_arguments_do_not_trigger_unscoped_query(self):
        with patch.object(assistant_workload, "query_work_items") as query:
            for name, args in (
                ("query_tasks", {"scope": "person", "status": "overdue"}),
                ("query_tasks", {"scope": "project", "status": "overdue"}),
                ("query_tasks", {"assignee_name": " "}), ("query_tasks", {"project_name": None}),
                ("query_tasks", {"project_name": "《》"}), ("query_tasks", {"scope": ""}),
                ("query_tasks", {"use_current_project": True}),
                ("tasks", {"keyword": "甲项目", "project_id": 91}),
                ("tasks", {"keyword": "甲项目", "project_name": "乙项目"}),
                ("mine", {"scope": "all"}), ("query_tasks", []),
            ):
                with self.subTest(name=name, args=args):
                    result = tools.execute_tool(self.user, name, args)
                    self.assertIn(result["status"], ("error", "not_found", "ambiguous"))
                    self.assertEqual(result["count"], 0)
            query.assert_not_called()
        self.assertIn("parameters", tools.tool_catalog_summary()[0])

    def test_summary_and_todo_display_include_exact_prefill_advice(self):
        project = Project(pk=11, name="演练项目" * 15, reporter=self.user)
        advice = "建议补充验收记录。"
        args = dict(project=project, user=self.user, title="核查", plans_text="核对变化。", advice_text=advice)
        todo = tools.build_draft_payload(**args, draft_kind="todo", progress_text="核对" * 500)
        self.assertEqual(len(todo["fields"]["title"]), 60)
        self.assertEqual(todo["text"], project.name + "\n" + todo["fields"]["description"])
        self.assertLessEqual(len(todo["fields"]["description"]), 800)
        self.assertTrue(todo["fields"]["description"].endswith(advice))
        with patch.object(tools, "can_write_summary", return_value=True):
            summary = tools.build_draft_payload(**args, draft_kind="summary")
        self.assertIn(summary["plans"], summary["text"])
        self.assertTrue(summary["plans"].endswith(advice))

    def test_unavailable_current_project_never_falls_back_to_another_object(self):
        with (patch.object(tools, "_current_context_project", return_value=None),
              patch.object(assistant_workload, "query_work_items") as query,
              patch.object(assistant_reports, "answer") as report):
            for name, args in (
                ("query_tasks", {}), ("get_project_brief", {}), ("search_notes", {}),
                ("query_events_milestones", {"kind": "events"}),
                ("get_ops_report", {"report_type": "remediation"}), ("prepare_draft", {"draft_kind": "todo"}),
            ):
                with self.subTest(name=name):
                    value = tools.execute_tool(self.user, name, {"use_current_project": True, **args},
                                               context={"project_id": 22}, state={"project": 11})
                    self.assertEqual(value["status"], "not_found")
            query.assert_not_called()
            report.assert_not_called()

    def test_remediation_count_excludes_navigation_citations(self):
        with patch.object(assistant_reports, "items_for", return_value=[]) as rows:
            result = tools.execute_tool(self.user, "get_ops_report", {"report_type": "remediation", "mine": True})
        self.assertEqual(rows.call_args.kwargs["scope"], "mine")
        self.assertEqual((result["status"], result["count"]), ("empty", 0))
        self.assertEqual(len(result["citations"]), 2)

    def test_manual_preserves_chapter_and_permissions(self):
        chapters = [(10, {"title": "消息推送", "body": "配置消息推送。"})]
        with patch.object(tools.assistant, "_match_manual_sections", return_value=chapters) as find:
            result = tools.execute_tool(self.user, "open_guide", {"feature": "使用手册"}, question="怎么配置消息推送？")
        find.assert_called_once_with("怎么配置消息推送？")
        self.assertEqual(result["citations"][0]["title"], "使用手册 · 消息推送")
        self.assertEqual(result["citations"][0]["route"], "#manual")
        self.assertNotIn("/push", str(result))

    def test_draft_tool_exposes_pending_actions_but_keeps_source_and_full_draft_local(self):
        project = Project(pk=11, name="演练项目", reporter=self.user)
        meta = {"plans_text": "待确认：核实演练窗口", "top_pending": {"title": "核实演练窗口"},
                "progress_text": "关联事件内部处置记录"}
        draft = {"text": "完整草稿含关联事件内部处置记录", "kind": "todo"}
        response = {"answer": "草稿待确认", "draft": draft, "_draft_meta": meta}
        with (patch.object(tools, "_current_context_project", return_value=project),
              patch("ops.assistant_agent.draft", return_value=response)):
            res = tools.execute_tool(self.user, "prepare_draft", {"draft_kind": "todo", "use_current_project": True})
        self.assertEqual(res["summary"], response["answer"])
        self.assertEqual(res["_draft_meta"], meta)
        self.assertIn("核实演练窗口", res["facts"])
        self.assertIn("建议", res["facts"])
        self.assertNotIn("内部处置记录", res["facts"])

    def test_handling_is_not_inferred_from_a_cause_or_manual_description(self):
        cause = Incident(pk=1, reason="仅有原因", affected_service="演练服务")
        events = [ProjectEvent(pk=1, incident=cause, title="仅有原因"),
                  ProjectEvent(pk=2, title="仅手填", description="建议下次复核"),
                  ProjectEvent(pk=3, title="未填")]
        handled, background, _ = knowledge.classify_linked_events(events)
        self.assertEqual(handled, [])
        self.assertIn("仅有原因", str(background))
        self.assertIn("建议下次复核", str(background))
        events.append(ProjectEvent(pk=4, title="有处理过程", incident=Incident(pk=4, handle_process="已恢复功能")))
        handled, _, references = knowledge.classify_linked_events(events)
        self.assertEqual([h["handle_process"] for h in handled], ["已恢复功能"])
        self.assertEqual(references[0].pk, 4)


class AssistantToolReadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Person.objects.create(username="tool_user", first_name="演练成员")
        cls.other = Person.objects.create(username="other_user", first_name="其他成员")
        cls.first = Project.objects.create(name="演练检查长项目", reporter=cls.user)
        cls.second = Project.objects.create(name="存储治理", reporter=cls.other)
        due = timezone.localdate() - timedelta(days=2)
        for project, user, prefix, count in ((cls.first, cls.user, "甲任务", 7), (cls.second, cls.other, "乙任务", 1)):
            ms = Milestone.objects.create(title="演练阶段", project=project)
            for n in range(count):
                Todo.objects.create(title=f"{prefix}{n}", assignee=user, milestone=ms, end_date=due)

    def test_each_step_reads_its_own_project_even_in_reverse_order(self):
        steps = [(self.first, "甲任务", "乙任务", 7), (self.second, "乙任务", "甲任务", 1)]
        for order in (steps, steps[::-1]):
            state = {}
            for project, expected, excluded, total in order:
                result = tools.execute_tool(self.user, "tasks", {"keyword": project.name, "status": "overdue"},
                                            question="演练检查长项目和存储治理分别有哪些逾期待办", state=state)
                self.assertIn(expected, result["facts"])
                self.assertNotIn(excluded, result["facts"])
                self.assertEqual((result["count"], result["displayed_count"]), (total, min(5, total)))
                self.assertTrue(any(c["route"].startswith(f"/projects/{project.pk}?") for c in result["citations"]))
                state = result["state_patch"]
                self.assertEqual(state["project"], project.pk)

    def test_project_counts_and_task_counts_have_separate_units_and_scopes(self):
        now = timezone.localdate()
        stage = Milestone.objects.get(project=self.first)
        Todo.objects.create(milestone=stage, title="今天到期", assignee=self.user, end_date=now, block_reason="待确认")
        with patch.object(assistant_workload, "items_for", wraps=assistant_workload.items_for) as read:
            tasks = tools.execute_tool(self.user, "query_tasks", {"scope": "all", "status": "overdue"})
            projects = tools.execute_tool(self.user, "query_projects", {"scope": "all", "status": "overdue"})
            mine = tools.execute_tool(self.user, "query_tasks", {"scope": "mine", "date_by": "due", "period": "today"})
            self.assertEqual(read.call_count, 3)
        self.assertEqual((tasks["stats"]["matched_total"], tasks["stats"]["displayed_count"]), (8, 5))
        self.assertEqual(tasks["stats"]["overdue_by_kind"], {"todo": 8, "remediation": 0})
        self.assertEqual(projects["stats"]["matched_total"], 2)
        self.assertEqual(projects["stats"]["tasks"]["matched_total"], 8)
        self.assertEqual(projects["stats"]["tasks"]["by_status"], tasks["stats"]["by_status"])
        stats = mine["stats"]
        self.assertEqual((stats["start_date"], stats["end_date"], stats["date_by"]),
                         (now.isoformat(), now.isoformat(), "due"))
        self.assertEqual(stats["by_status"], {"pending": 1, "done": 0, "overdue": 0, "blocked": 1})

    def test_person_and_project_followups_never_widen_to_global(self):
        for scope, selector in (("person", {"assignee_name": self.user.username}),
                                ("project", {"project_name": self.first.name})):
            result = tools.execute_tool(self.user, "query_tasks", {"scope": scope, **selector})
            followup = tools.execute_tool(self.user, "query_tasks", {"scope": scope, "status": "overdue"},
                                          state=result["state_patch"])
            self.assertEqual(followup["count"], 7)
            self.assertNotIn("乙任务", followup["facts"])
            empty = tools.execute_tool(self.user, "query_tasks", {"scope": scope, "status": "blocked"},
                                       state=followup["state_patch"])
            self.assertEqual((empty["status"], empty["count"]), ("empty", 0))
        with patch.object(assistant_workload, "items_for") as read:
            for selector in ({"project_name": "演练检查长项目不存在"}, {"assignee_name": "查无此人"}):
                result = tools.execute_tool(self.user, "query_tasks", selector)
                self.assertEqual(result["status"], "not_found")
            read.assert_not_called()

    def test_filter_only_followup_retains_person_project_and_date(self):
        stage = Milestone.objects.get(project=self.first)
        today = timezone.localdate()
        due = today - timedelta(days=2)
        Todo.objects.create(title="另一个日期", milestone=stage, assignee=self.user, end_date=today)
        Todo.objects.create(title="另一个人", milestone=stage, assignee=self.other, end_date=due)
        other = Milestone.objects.get(project=self.second)
        Todo.objects.create(title="另一个项目", milestone=other, assignee=self.user, end_date=due)
        start = tools.execute_tool(self.user, "query_tasks", {
            "scope": "person", "assignee_name": self.user.username, "project_name": self.first.name,
            "date_by": "due", "date_from": due.isoformat(), "date_to": due.isoformat(), "status": "pending"})
        self.assertEqual(start["count"], 7)
        for filters in ({}, {"status": "pending"}, {"scope": "person", "status": "pending"}):
            with self.subTest(filters=filters):
                reply = tools.execute_tool(self.user, "query_tasks", filters, state=start["state_patch"],
                                           context={"project_id": self.second.pk})
                self.assertEqual(reply["count"], 7)
                self.assertEqual(reply["state_patch"]["task_query"], start["state_patch"]["task_query"])
        reset = tools.execute_tool(self.user, "query_tasks", {"scope": "all"}, state=start["state_patch"])
        self.assertEqual(reset["count"], 11)
        Project.objects.filter(pk=self.first.pk).update(deleted_at=timezone.now())
        vanished = tools.execute_tool(self.user, "query_tasks", {}, state=start["state_patch"])
        self.assertEqual((vanished["count"], vanished["status"]), (0, "not_found"))

    def test_task_detail_then_filters_keep_original_list_scope(self):
        due = timezone.localdate() - timedelta(days=2)
        Todo.objects.create(milestone=Milestone.objects.get(project=self.first), assignee=self.other,
                            title="甲项目其他成员", end_date=due)
        Todo.objects.create(milestone=Milestone.objects.get(project=self.second), assignee=self.user,
                            title="乙项目本人任务", end_date=due)
        for selector, count in (({"scope": "mine"}, 8), ({"project_name": self.first.name}, 8),
                                ({"scope": "mine", "project_name": self.first.name}, 7),
                                ({"assignee_name": self.other.username, "project_name": self.first.name}, 1)):
            with self.subTest(selector=selector):
                start = tools.execute_tool(self.user, "query_tasks", {**selector, "kind": "todo"})
                detail = tools.execute_tool(self.user, "get_task_detail", {"ref_index": 1}, state=start["state_patch"])
                self.assertEqual(detail["status"], "ok")
                refined = tools.execute_tool(self.user, "query_tasks", {"status": "overdue"},
                                             state=detail["state_patch"], context={"project_id": self.second.pk})
                self.assertEqual(refined["count"], count)
                self.assertEqual(refined["scope"], start["scope"])
                self.assertEqual(refined["stats"]["kind_filter"], "todo")

    def test_filter_only_after_project_brief_uses_latest_project_not_old_query_or_page(self):
        page = {"project_id": self.second.pk}
        old = tools.execute_tool(self.user, "query_tasks", {"scope": "mine", "status": "done"})["state_patch"]
        brief = tools.execute_tool(self.user, "get_project_brief", {"project_name": self.first.name})
        for patch_state in (brief["state_patch"], {"tool": "page_brief", "project": self.first.pk,
                            "page_brief": {"scene": "project", "project_id": self.first.pk}}):
            state = {**old, **patch_state}
            with self.subTest(tool=state["tool"]):
                result = tools.execute_tool(self.user, "query_tasks", {"status": "overdue"}, context=page, state=state)
                self.assertEqual((result["scope"], result["count"]), (self.first.name, 7))
                self.assertNotIn("乙任务", result["facts"])
                switched = tools.execute_tool(self.user, "query_tasks", {"use_current_project": True},
                                              context=page, state=state)
                self.assertEqual((switched["scope"], switched["count"]), (self.second.name, 1))
                self.assertEqual(tools.execute_tool(self.user, "query_tasks", {"scope": "all"}, state=state)["count"], 8)
        self.assertEqual(tools.execute_tool(self.user, "query_tasks", {"status": "overdue"})["count"], 8)
        Project.objects.filter(pk=self.first.pk).update(deleted_at=timezone.now())
        with patch.object(assistant_workload, "items_for") as read:
            mixed = {**state, "bundle": [{"tool": "get_project_brief"}, {"tool": "get_project_brief"}]}
            self.assertEqual(tools.execute_tool(self.user, "query_tasks", {"kind": "todo"},
                                                state=mixed)["status"], "ambiguous")
            result = tools.execute_tool(self.user, "query_tasks", {"status": "overdue"}, context=page, state=state)
            self.assertEqual(result["status"], "not_found")
            read.assert_not_called()

    def test_filter_after_workbench_or_personal_summary_uses_current_assignments(self):
        page = {"project_id": self.second.pk}
        old = tools.execute_tool(self.user, "query_tasks", {"project_name": self.second.name})["state_patch"]
        states = []
        for name, args in (("get_page_brief", {"scene": "workbench"}),
                           ("get_personal_work_summary_material", {"date_range": "today"})):
            result = tools.execute_tool(self.user, name, args)
            self.assertIn(result["status"], ("ok", "empty"))
            states.append({**old, **result["state_patch"], "bundle": [{"tool": name, "args": args}]})
        Todo.objects.filter(title="甲任务0").update(assignee=self.other)
        for state in states:
            with self.subTest(tool=state["tool"]):
                query = {"status": "overdue"}
                reply = tools.execute_tool(self.user, "query_tasks", query, context=page, state=state)
                self.assertEqual((reply["scope"], reply["count"]), ("本人", 6))
                self.assertNotIn("乙任务", reply["facts"])
                self.assertNotIn("甲任务0", reply["facts"])
                for explicit, expected in (({"scope": "all"}, 8), ({"use_current_project": True}, 1)):
                    switched = tools.execute_tool(self.user, "query_tasks", {**query, **explicit}, context=page, state=state)
                    self.assertEqual(switched["count"], expected)
                mixed = {**state, "bundle": [*state["bundle"], {"tool": "get_project_brief"}]}
                with patch.object(assistant_workload, "items_for") as read:
                    self.assertEqual(tools.execute_tool(self.user, "query_tasks", query,
                                                        state=mixed)["status"], "ambiguous")
                    read.assert_not_called()
        self.assertEqual(tools.execute_tool(self.user, "query_tasks", {"status": "overdue"})["scope"], "全站")

    def test_filter_after_single_project_draft_keeps_original_project_or_stops(self):
        page = {"project_id": self.second.pk}
        old = tools.execute_tool(self.user, "query_tasks", {"scope": "mine", "status": "done"})["state_patch"]
        states = []
        for kind in ("summary", "todo"):
            args = {"draft_kind": kind, "project_name": self.first.name}
            result = tools.execute_tool(self.user, "prepare_draft", args)
            self.assertEqual(result["status"], "ok")
            state = {**old, **result["state_patch"], "bundle": [{"tool": "prepare_draft", "args": args}]}
            states.append(state)
            with self.subTest(kind=kind):
                query = {"status": "overdue"}
                reply = tools.execute_tool(self.user, "query_tasks", query, state=state, context=page)
                self.assertEqual((reply["scope"], reply["count"]), (self.first.name, 7))
                self.assertNotIn("乙任务", reply["facts"])
                switched = tools.execute_tool(self.user, "query_tasks", {**query, "scope": "all"}, state=state)
                self.assertEqual((switched["scope"], switched["count"]), ("全站", 8))
        Project.objects.filter(pk=self.first.pk).update(deleted_at=timezone.now())
        with patch.object(assistant_workload, "items_for") as read:
            for state in states:
                vanished = tools.execute_tool(self.user, "query_tasks", query, state=state, context=page)
                self.assertEqual(vanished["status"], "not_found")
                mixed = {**state, "bundle": [{"tool": "prepare_draft"}, *state["bundle"]]}
                self.assertEqual(tools.execute_tool(self.user, "query_tasks", query, state=mixed)["status"], "ambiguous")
            read.assert_not_called()

    def test_short_title_and_cleared_list_cannot_read_a_different_project(self):
        notes = [ProjectNote.objects.create(project=self.first, title="网关排障", content="旧记录", author=self.user)
                 for _ in range(2)]
        ProjectNote.objects.create(project=self.second, title="存储排障", content="其他项目记录", author=self.other)
        state = {"list_ids": [n.pk for n in notes], "ids": [n.pk for n in notes]}
        with patch.object(knowledge, "reading") as read:
            for selector, status in (({"short_title": "存储排障"}, "not_found"), ({"short_title": "网关排障"}, "ambiguous")):
                result = tools.execute_tool(self.user, "read_notes", selector, state=state)
                self.assertEqual(result["status"], status)
            state["list_ids"] = []
            result = tools.execute_tool(self.user, "read_notes", {"ref_indices": [1]}, state=state)
            self.assertEqual(result["status"], "not_found")
            read.assert_not_called()

    def test_paging_keeps_project_and_filters_after_switching_pages(self):
        for n in range(7):
            ProjectNote.objects.create(project=self.first, title=f"演练记录{n}", content="第一组", author=self.user)
        ProjectNote.objects.create(project=self.first, title="其他成员发布", content="第一组", author=self.other)
        ProjectNote.objects.create(project=self.second, title="其他项目", content="第二组", author=self.user)
        page = tools.execute_tool(self.user, "search_notes", {"use_current_project": True, "mine": True},
                                  context={"project_id": self.first.pk})
        following = tools.execute_tool(self.user, "search_notes", {"page": 2}, state=page["state_patch"],
                                       context={"project_id": self.second.pk})
        self.assertEqual((following["count"], following["displayed_count"]), (7, 2))
        self.assertEqual(following["state_patch"]["project"], self.first.pk)
        self.assertTrue(following["state_patch"]["filters"]["mine"])
        self.assertTrue(set(following["state_patch"]["list_ids"]).isdisjoint(page["state_patch"]["list_ids"]))

    def test_handled_event_after_third_item_is_cited_by_detail_and_analysis(self):
        note = ProjectNote.objects.create(project=self.first, title="核查方法", content="建议核实", author=self.user)
        events = [ProjectEvent(pk=n, title="事件", description="建议下次复核") for n in range(1, 4)]
        events.append(ProjectEvent(pk=4, title="第四项", incident=Incident(pk=4, handle_process="已恢复功能")))
        with patch.object(knowledge, "source_details", return_value=(events, [], [])):
            detail = knowledge.detail(self.user, note, "note")
            read = tools.execute_tool(self.user, "read_notes", {"ref_indices": [1]}, state={"list_ids": [note.pk]})
        for result, key in ((detail, "answer"), (read, "facts")):
            self.assertIn("已恢复功能", result[key])
            self.assertTrue(any(c["route"].endswith("&event=4") for c in result["citations"]))

    def test_read_notes_distinguishes_handling_background_and_pending_by_original_position(self):
        group = ProjectGroup.objects.create(name="助手核验事件组", kind="events")
        project = Project.objects.create(name="网关运行验证", reporter=self.user, group=group)
        incident = Incident.objects.create(jira_key="TEST-912", reason="连接不足", handle_process="切换备用连接池")
        event = ProjectEvent.objects.create(project=project, title="连接异常", incident=incident)
        case = EventRemediation.objects.create(incident=incident, owner=self.user)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="补充并发告警", assignee=self.user)
        manual = ProjectEvent.objects.create(project=project, title="人工记录", description="建议下次降低并发")
        first, second, third = [
            ProjectNote.objects.create(project=project, author=self.user, title=title, content=body)
            for title, body in (("网关依赖", "核对依赖。"), ("超时手册", "建议扩容。"), ("参考步骤", "建议调整阈值。"))
        ]
        ProjectNoteMetadata.objects.create(note=second, event_ids=[event.pk])
        ProjectNoteMetadata.objects.create(note=third, event_ids=[manual.pk])
        state = {"list_ids": [first.pk, second.pk, third.pk]}
        with patch.object(knowledge, "items_for", wraps=knowledge.items_for) as read:
            result = tools.execute_tool(self.user, "read_notes", {"ref_indices": [2, 3], "focus": "handling"}, state=state)
            read.assert_called_once()
        self.assertEqual([(n["ref_index"], n["handling_records"], n["pending_tasks"]) for n in result["stats"]["notes"]],
                         [(2, 1, 1), (3, 0, 0)])
        body, background = result["facts"].split("原列表第 3 篇")
        for text in (incident.handle_process, incident.reason, second.content, task.title):
            self.assertIn(text, body)
            self.assertNotIn(text, background)
        self.assertIn(manual.description, background)
        self.assertIn("未查到实际处置记录", background)
        related = tools.execute_tool(self.user, "read_notes", {"ref_indices": [2], "focus": "pending"}, state=state)
        self.assertEqual(related["state_patch"]["tasks"], [["short_remediation", task.pk, project.pk]])
        self.assertIn(task.title, [item["title"] for item in related["citations"]])
        selected = tools.execute_tool(self.user, "read_notes", {"ref_indices": [1]}, state=related["state_patch"])
        self.assertEqual(selected["state_patch"]["tasks"], [])
        with patch.object(knowledge, "items_for") as read:
            answer = tools.execute_tool(self.user, "read_notes", {"focus_related_only": True},
                                        state=selected["state_patch"])
            read.assert_not_called()
        self.assertEqual(answer["stats"]["notes"][0]["linked_events"], 0)
        self.assertEqual(answer["state_patch"]["tasks"], [])
        self.assertEqual([c["title"] for c in answer["citations"]], [first.title])
        for key in ("facts", "summary"):
            self.assertIn("未查到可见的关联事件", answer[key])
            self.assertIn("无法确认当时是否解决", answer[key])
            self.assertIn(first.content, answer[key])
            self.assertNotIn(incident.handle_process, answer[key])
            self.assertNotIn(task.title, answer[key])

    def test_meeting_ordinal_refers_to_original_list_and_current_meeting_does_not_fall_back(self):
        today = timezone.localdate()
        for title in ("第一组演练", "第二组演练"):
            Meeting.objects.create(title=title, host=self.user, start_date=today, end_date=today, kind="week")
        state = tools.execute_tool(self.user, "query_meetings", {})["state_patch"]
        original_first = state["meetings"][0]
        for index in (2, 1):
            result = tools.execute_tool(self.user, "get_meeting_detail", {"ref_index": index}, state=state)
            state.update(result["state_patch"])
        self.assertEqual(state["meeting_focus"]["id"], original_first)
        missing = tools.execute_tool(self.user, "get_meeting_detail", {"use_current_meeting": True}, state=state)
        self.assertEqual(missing["status"], "not_found")

    def test_meeting_citation_and_body_keep_the_same_independent_revision(self):
        today = timezone.localdate()
        meeting = Meeting.objects.create(title="核对版次", host=self.user, start_date=today, end_date=today,
                                         kind="week", status="ended", snapshot={"projects": []})
        for edition, number, value in (("execution", 1, "执行记录"), ("km", 1, "原定方案"), ("km", 2, "新定方案")):
            MinutesRevision.objects.create(meeting=meeting, edition=edition, revision=number, at=timezone.now(),
                                           sections=[{"heading": "议题", "lines": [value]}])
        tool = "get_meeting_detail"
        first = tools.execute_tool(self.user, tool, {"use_current_meeting": True}, context={"meeting_id": meeting.pk})
        self.assertIn("执行记录", first["facts"])
        self.assertNotIn("新定方案", first["facts"])
        chosen = tools.execute_tool(self.user, tool, {"edition": "km", "revision": 1}, state=first["state_patch"])
        again = tools.execute_tool(self.user, tool, {}, state=chosen["state_patch"])
        for result in (chosen, again):
            self.assertIn("原定方案", result["facts"])
            self.assertNotIn("新定方案", result["facts"])
            self.assertTrue(any(c["route"].endswith("edition=km&revision=1") for c in result["citations"]))
