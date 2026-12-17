from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.utils import timezone

from .jira import apply_gateway_result, refresh_gateway_statuses, RefreshSummary
from .jira_create_api import READBACK_FAILED
from .jira_statuses import statuses
from .models import (
    EventRemediation, Incident, Milestone, Person, Project, ProjectEvent, ProjectGroup,
    RemediationJira, RemediationTask, Todo,
)

URL = "/api/jira/statuses"


class JiraStatusesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.viewer = Person.objects.create(username="viewer", role="member")
        cls.owner = Person.objects.create(username="owner", role="sre")
        cls.project = Project.objects.create(name="普通项目", reporter=cls.owner)
        cls.point = Milestone.objects.create(project=cls.project, title="交付")
        cls.todo = Todo.objects.create(
            pk=101, milestone=cls.point, title="普通待办", assignee=cls.owner, jira_gateway=True,
            jira_key="WORK-1", jira_status="待复核 / Review", sync_state="synced", sync_error=READBACK_FAILED,
        )
        cls.group = ProjectGroup.objects.create(name="事件核对", kind="events")
        cls.events = Project.objects.create(name="事件项目", group=cls.group, reporter=cls.owner)
        cls.incident = Incident.objects.create(reason="共享事件", jira_key="EVENT-1")
        ProjectEvent.objects.create(project=cls.events, incident=cls.incident, title="事件")
        cls.case = EventRemediation.objects.create(incident=cls.incident, owner=cls.owner)
        cls.task = RemediationTask.objects.create(
            pk=101, remediation=cls.case, title="整改待办", plan="short", assignee=cls.owner,
        )
        RemediationJira.objects.create(
            pk=201, task=cls.task, jira_gateway=True, jira_key="FIX-1", jira_status="已关闭", state="synced",
            payload={"description": "不应读取"},
        )

    def setUp(self):
        self.client.force_login(self.viewer)

    def get(self, **params):
        response = self.client.get(URL, params)
        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_deduplicates_same_gateway_key_and_skips_unchanged_writes(self):
        RemediationJira.objects.filter(task=self.task).update(jira_key="WORK-1")
        with patch("ops.jira.issue_status", return_value={"jira_status": "已确认"}) as query:
            refresh_gateway_statuses()
            query.assert_called_once_with("WORK-1")
            self.todo.refresh_from_db()
            self.assertEqual((self.todo.jira_status, self.todo.sync_error), ("已确认", ""))
            self.assertEqual(RemediationJira.objects.get().jira_status, "已确认")
            with self.assertNumQueries(2):
                refresh_gateway_statuses()

    def test_first_success_clears_a_simultaneous_initial_failure_without_losing_other_errors(self):
        Todo.objects.filter(pk=self.todo.pk).update(jira_status="", sync_error="")
        self.todo.refresh_from_db()
        report = RefreshSummary("gateway")
        apply_gateway_result([self.todo], report, None, "transport")
        apply_gateway_result([self.todo], report, {"jira_status": "新状态"}, None)
        self.todo.refresh_from_db()
        self.assertEqual((self.todo.jira_status, self.todo.sync_error), ("新状态", ""))
        Todo.objects.filter(pk=self.todo.pk).update(sync_error="其他错误")
        apply_gateway_result([self.todo], report, {"jira_status": "下一阶段"}, None)
        self.todo.refresh_from_db()
        self.assertEqual(self.todo.sync_error, "其他错误")

    def test_late_gateway_response_cannot_replace_newer_record_or_relabel_a_different_issue(self):
        report = RefreshSummary("gateway")
        Todo.objects.filter(pk=self.todo.pk).update(jira_status="最新状态", sync_error="")
        apply_gateway_result([self.todo], report, {"jira_status": "迟到的旧状态"}, None)
        self.todo.refresh_from_db()
        self.assertEqual(self.todo.jira_status, "最新状态")
        Todo.objects.filter(pk=self.todo.pk).update(jira_key="WORK-3")
        apply_gateway_result([self.todo], report, None, "transport")
        self.todo.refresh_from_db()
        self.assertEqual((self.todo.jira_key, self.todo.sync_error), ("WORK-3", ""))

    def test_same_id_separate_kinds_and_only_visible_status_fields(self):
        # Members can read the all-project list without permission to edit these items.
        rows = self.client.get("/api/work-items", {"scope": "all"}).json()
        self.assertEqual({(r["item_kind"], r["id"]) for r in rows}, {("todo", 101), ("short_remediation", 101)})
        self.assertFalse(any(r["can_edit"] for r in rows))
        with patch("ops.jira_create_api._post") as gateway, patch("ops.jira_client.Client.request") as sdk:
            result = self.get(todo_ids="101,101", task_ids="101,201")
            gateway.assert_not_called()
            sdk.assert_not_called()
        self.assertEqual(result, {
            "todos": [{"id": 101, "jira_key": "WORK-1", "jira_status": "待复核 / Review",
                       "sync_state": "synced", "sync_error": READBACK_FAILED}],
            "tasks": [{"id": 101, "jira_key": "FIX-1", "jira_status": "已关闭",
                       "sync_state": "synced", "sync_error": ""}],
        })
        RemediationJira.objects.filter(task=self.task).update(detail=READBACK_FAILED)
        self.assertEqual(self.get(task_ids=101)["tasks"][0]["sync_error"], READBACK_FAILED)

    def test_requires_authorized_session_and_get(self):
        self.assertEqual(self.client.post(URL, {"todo_ids": "101"}).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(URL, {"todo_ids": 101}).status_code, 401)
        self.client.force_login(Person.objects.create(username="pending", role="pending"))
        self.assertEqual(self.client.get(URL, {"task_ids": 101}).status_code, 403)

    def test_invalid_query_and_combined_limit(self):
        for params in (
            {}, {"other": 1}, {"todo_ids": ""}, {"task_ids": "1,,2"}, {"todo_ids": "0"},
            {"task_ids": "-1"}, {"todo_ids": "1.2"}, {"task_ids": str(2**63)},
            {"todo_ids": ["1", "2"]}, {"todo_ids": "101", "task_ids": ",".join(map(str, range(1, 101)))},
            {"todo_ids": ",".join(["101"] * 101)},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(URL, params).status_code, 400)
        result = self.get(todo_ids=101, task_ids=",".join(map(str, range(1, 100))))
        self.assertEqual([row["id"] for row in result["todos"]], [101])
        self.assertEqual(result["tasks"], [])

    def test_event_milestone_keys_match_worker_eligibility(self):
        Project.objects.filter(pk=self.project.pk).update(group=self.group)
        for status, state in (("doing", "synced"), ("done", "failed"), ("done", "synced")):
            with self.subTest(status=status, state=state):
                Todo.objects.filter(pk=101).update(status=status, sync_state=state)
                eligible = status == "done" and state == "synced"
                with patch("ops.jira.issue_status", return_value={"jira_status": "已核验"}) as query:
                    refresh_gateway_statuses()
                keys = [call.args[0] for call in query.call_args_list]
                self.assertEqual("WORK-1" in keys, eligible)
                self.assertEqual([row["id"] for row in self.get(todo_ids=101)["todos"]], [101] if eligible else [])

    def test_late_success_skips_changed_sync_state(self):
        Todo.objects.filter(pk=101).update(sync_state="queued")
        apply_gateway_result([self.todo], RefreshSummary("gateway"), {"jira_status": "过期回复"}, None)
        self.todo.refresh_from_db()
        self.assertEqual((self.todo.jira_status, self.todo.sync_error), ("待复核 / Review", READBACK_FAILED))

    def test_deleted_unlinked_and_invisible_records_are_omitted(self):
        empty = {"todos": [], "tasks": []}
        Todo.objects.filter(pk=101).update(deleted=True)
        self.assertEqual(self.get(todo_ids=101), empty)
        Todo.objects.filter(pk=101).update(deleted=False)
        Milestone.objects.filter(pk=self.point.pk).update(deleted=True)
        self.assertEqual(self.get(todo_ids=101), empty)
        Milestone.objects.filter(pk=self.point.pk).update(deleted=False)
        Project.objects.filter(pk=self.project.pk).update(deleted_at=timezone.now())
        ProjectGroup.objects.filter(pk=self.group.pk).update(kind="standard")
        self.assertEqual(self.get(todo_ids=101, task_ids=101), empty)
        ProjectGroup.objects.filter(pk=self.group.pk).update(kind="events")
        Project.all_objects.filter(pk=self.project.pk).update(deleted_at=None)
        Todo.objects.filter(pk=101).update(jira_key=None)
        RemediationJira.objects.filter(task=self.task).update(jira_key=None)
        self.assertEqual(self.get(todo_ids=101, task_ids=101), empty)

    def test_shared_remediation_visible_until_last_link_deleted(self):
        other = Project.objects.create(name="历史事件项目", status="completed", group=self.group, reporter=self.owner)
        ProjectEvent.objects.create(project=other, incident=self.incident, title="同一事件")
        self.assertEqual(len(self.get(task_ids=101)["tasks"]), 1)
        Project.objects.filter(pk=self.events.pk).update(deleted_at=timezone.now())
        self.assertEqual(len(self.get(task_ids=101)["tasks"]), 1)
        Project.objects.filter(pk=other.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.get(task_ids=101), {"todos": [], "tasks": []})

    def test_batched_reads_do_not_select_task_text_or_jira_payload(self):
        event = ProjectEvent.objects.create(project=self.events, title="手工事件", recorder=self.owner)
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(pk=102, remediation=case, plan="long", title="整改", assignee=self.owner)
        RemediationJira.objects.create(task=task, jira_gateway=False, jira_key="SDK-2", state="synced", payload={})
        Todo.objects.create(pk=102, milestone=self.point, title="检查", assignee=self.owner,
                            jira_key="SDK-3", sync_state="synced")
        request = RequestFactory().get(URL, {"todo_ids": "101,102", "task_ids": "101,102"})
        request.user = self.viewer
        with self.assertNumQueries(2) as queries:
            response = statuses(request)
        self.assertContains(response, "SDK-2")
        self.assertContains(response, "SDK-3")
        for query in queries:
            for field in ("title", "description", "payload", "jira_baseline", "jira_assignee", "work_notes"):
                self.assertNotIn(field, query["sql"].lower())
