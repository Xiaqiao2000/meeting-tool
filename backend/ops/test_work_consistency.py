"""Cross-check the same work across the board, health, reminders, Jira and exports."""
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from .jira import next_job, refresh_gateway_statuses, refresh_statuses
from .jira_client import JiraError
from .test_jira_fixture import with_local_jira
from .models import (
    EventRemediation, Incident, JiraJob, Meeting, Milestone, Person, Project, ProjectEvent,
    ProjectGroup, RemediationJira, RemediationTask, Todo, WorkHistory,
)
from .projects import queue_job
from .remediation_jira import next_remediation_job


class WorkConsistencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.make_aware(datetime(2026, 1, 1, 12))
        cls.today = timezone.localdate(cls.now)
        cls.me = Person.objects.create(username="reviewer", role="sre", push_mobile="mock-local")
        cls.other = Person.objects.create(username="peer")
        cls.group = ProjectGroup.objects.create(kind="events", name="共享整改联测组")
        with patch("django.utils.timezone.now", return_value=cls.now - timedelta(days=20)):
            cls.p = Project.objects.create(name="普通甲", reporter=cls.me)
            cls.p.followers.add(cls.me, cls.other)
            cls.stage = Milestone.objects.create(project=cls.p, title="一期")
            cls.a, cls.b = (Project.objects.create(name=name, reporter=cls.me, group=cls.group)
                            for name in ("共享事件甲", "共享事件乙"))
            incident = Incident.objects.create(jira_key="INC-123", reason="同一事件")
            cls.ea, cls.eb = (ProjectEvent.objects.create(project=p, incident=incident, title="同一个事件")
                              for p in (cls.a, cls.b))
            cls.case = EventRemediation.objects.create(incident=incident, owner=cls.me)
        cls.pa = f"/api/projects/{cls.a.pk}/events/{cls.ea.pk}/remediation"
        cls.pb = f"/api/projects/{cls.b.pk}/events/{cls.eb.pk}/remediation"

    def setUp(self):
        self.enterContext(patch("django.utils.timezone.now", return_value=self.now))
        self.client.force_login(self.me)

    def get(self, path="/api/work-items", **params):
        resp = self.client.get(path, params)
        self.assertEqual(resp.status_code, 200, resp.content[:160])
        return resp.json()

    def change(self, path, method="patch", code=200, **data):
        resp = getattr(self.client, method)(path, data, content_type="application/json")
        self.assertEqual(resp.status_code, code, resp.content[:200])
        return resp.json() if resp.content else None

    def export(self, **params):
        response = self.client.get("/api/work-items/export", params)
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content), read_only=True)
        try:
            return list(book.active.values)[1:]
        finally:
            book.close()

    def board(self):
        return {item["key"]: item["rows"] for group in self.get("/api/workbench")["groups"] for item in group["items"]}

    def health(self):
        return {item["id"]: item for item in self.get("/api/analytics")["projects"]}

    def preview(self, kind="overdue_todo"):
        rule = self.change("/api/push/rules", "post", 201, name="预览规则", kind=kind, group_id="local-only",
                           weekdays=[self.today.isoweekday()], enabled=False)
        return self.get(f"/api/push/rules/{rule['id']}/preview")["task_items"]

    def task(self, **fields):
        return Todo.objects.create(title="普通", assignee=self.me, milestone=self.stage, **fields)

    def fix(self, **fields):
        return RemediationTask.objects.create(title="整改", remediation=self.case, assignee=self.me, plan="short", **fields)

    def test_shared_plan_edit_counts_for_all_live_links(self):
        self.change(self.pa, version=1, short_plan="统一补救")
        self.assertEqual(self.get(self.pb)["short_plan"], "统一补救")
        data = self.health()
        self.assertEqual([data[p.pk]["days_since_update"] for p in (self.a, self.b)], [0, 0])
        self.assertEqual([r["id"] for r in self.board()["stale"]], [self.p.pk])

    def test_deleting_last_shared_task_is_still_project_activity(self):
        with patch("django.utils.timezone.now", return_value=self.now - timedelta(days=19)):
            fix = self.fix()
        self.change(self.pa + f"/tasks/{fix.pk}", "delete", 204, version=1)
        data = self.health()
        self.assertEqual([data[p.pk]["days_since_update"] for p in (self.a, self.b)], [0, 0])
        self.assertEqual([r["id"] for r in self.board()["stale"]], [self.p.pk])

    def test_legacy_ordinary_todo_cannot_reopen_under_event_project(self):
        task = self.task(status="done", completed_at=self.now, end_date=self.today - timedelta(days=2))
        self.change(f"/api/projects/{self.p.pk}", version=1, group_id=self.group.pk)
        self.change(f"/api/todos/{task.pk}", code=409, status="open", version=1)
        task.refresh_from_db()
        self.assertEqual((task.status, task.version), ("done", 1))
        self.assertEqual(self.board()["overdue"], [])
        self.assertEqual(self.health()[self.p.pk]["overdue"], 0)
        self.assertEqual(self.get(filter="overdue"), [])
        self.assertEqual(self.preview(), [])

    def test_linked_ordinary_tasks_still_refresh_after_project_becomes_event_group(self):
        common = dict(status="done", completed_at=self.now, sync_state="synced", jira_status="待处理")
        gateway = self.task(jira_key="OLD-1", jira_gateway=True, **common)
        sdk = self.task(jira_key="OLD-2", jira_gateway=False, **common)
        self.change(f"/api/projects/{self.p.pk}", version=1, group_id=self.group.pk)
        client = Mock()
        client.read.return_value = {"status": {"name": "重新打开"}}
        with patch("ops.jira.issue_status", return_value={"jira_status": "已验收"}) as query:
            refresh_gateway_statuses()
            refresh_statuses(client)
            rows = self.get("/api/jira/statuses", todo_ids=f"{gateway.pk},{sdk.pk}")["todos"]
            self.assertEqual({t["jira_key"]: t["jira_status"] for t in rows},
                             {"OLD-1": "已验收", "OLD-2": "重新打开"})
            self.assertEqual(Todo.objects.filter(pk__in=[gateway.pk, sdk.pk], status="done").count(), 2)
            query.assert_called_once_with("OLD-1")
            client.read.assert_called_once()
            self.stage.deleted = True
            self.stage.save()
            refresh_gateway_statuses()
            refresh_statuses(client)
            query.assert_called_once()
            client.read.assert_called_once()

    @with_local_jira
    def test_legacy_task_keeps_daily_jira_access_but_not_live_host_override(self):
        first = self.task(status="done", completed_at=self.now)
        second = Todo.objects.create(milestone=self.stage, title="成员完成", assignee=self.other,
                                     status="done", completed_at=self.now)
        self.change(f"/api/projects/{self.p.pk}", version=1, group_id=self.group.pk)
        host = Person.objects.create(username="unrelated-host")
        meeting = Meeting.objects.create(
            title="事件周会", host=host, kind="week", status="live", start_date=self.today, end_date=self.today,
            agenda=[{"project_id": self.p.pk, "minutes": 5}],
        )
        self.client.force_login(host)
        items = self.get(scope="all", project_id=self.p.pk, status="done")
        self.assertEqual(len(items), 2)
        self.assertFalse(any(r["can_create_jira"] for r in items))
        self.assertTrue(all(r["milestone_id"] == self.stage.pk and not r["event_id"] for r in items))
        self.assertEqual(self.get(f"/api/meetings/{meeting.pk}")["projects"][0]["todos"], [])
        for options in ({}, {"meeting_id": meeting.pk}):
            resp = self.change("/api/jira/submit", "post", 202, todo_ids=[first.pk, second.pk], **options)
            self.assertEqual([r["state"] for r in resp], ["failed", "failed"])
        self.assertFalse(JiraJob.objects.exists())
        self.client.force_login(self.other)
        self.assertEqual([r["id"] for r in self.get(scope="all") if r["can_create_jira"]], [second.pk])
        resp = self.change("/api/jira/submit", "post", 202, todo_ids=[first.pk, second.pk])
        self.assertEqual([r["state"] for r in resp], ["failed", "queued"])
        self.client.force_login(self.me)
        resp = self.change("/api/jira/submit", "post", 202, todo_ids=[first.pk])
        self.assertEqual(resp[0]["state"], "queued")
        self.assertCountEqual(JiraJob.objects.values_list("todo_id", flat=True), [first.pk, second.pk])

    def test_archive_timestamp_alone_excludes_project_from_current_trend(self):
        self.task(status="done", completed_at=self.now)
        self.fix()
        self.p.archived_at = self.now
        self.p.end_date = self.today - timedelta(days=3)
        self.p.save()
        self.assertEqual([r["title"] for r in self.get(archived=1)], ["普通"])
        self.assertEqual([r["title"] for r in self.get()], ["整改"])
        self.assertNotIn(self.p.pk, self.health())
        trend = self.get("/api/analytics")["trend"][-1]
        self.assertEqual((trend["delayed"], trend["rate"]), (0, 0))

    def test_empty_milestone_is_actionable_only_while_project_is_ordinary(self):
        self.change(f"/api/milestones/{self.stage.pk}", version=1, end_date=str(self.today - timedelta(days=1)))
        path = f"/api/projects/{self.p.pk}"
        self.assertEqual([r["id"] for r in self.board()["milestones"]], [self.stage.pk])
        self.assertEqual(self.health()[self.p.pk]["health"], "risk")
        project = self.change(path, version=1, group_id=self.group.pk)
        self.assertEqual(self.board()["milestones"], [])
        self.assertEqual(self.health()[self.p.pk]["health_reasons"], [])
        self.change(path, version=project["version"], group_id=None)
        self.assertEqual([r["id"] for r in self.board()["milestones"]], [self.stage.pk])
        self.assertEqual(self.health()[self.p.pk]["health"], "risk")

    def test_search_and_export_include_only_visible_shared_project_names(self):
        self.fix()
        names = [self.a.name, self.b.name]
        for name in names:
            row, = self.get(scope="team", q=name)
            self.assertEqual((row["project_ids"], row["project_names"]), ([self.a.pk, self.b.pk], names))
        self.a.reporter = self.other
        self.a.save()
        self.assertEqual(self.get(scope="team", q=self.a.name), [])
        row, = self.get(scope="team", q=self.b.name)
        self.assertEqual((row["project_ids"], row["project_names"]), ([self.b.pk], [self.b.name]))
        for scope, expected in (("all", "、".join(names)), ("team", self.b.name)):
            self.assertEqual([r[0] for r in self.export(scope=scope, q=self.b.name)], [expected])

    def test_archived_and_active_links_have_separate_scopes(self):
        self.task(status="doing", end_date=self.today - timedelta(days=1), block_reason="普通阻塞")
        self.fix(due_date=self.today - timedelta(days=15), block_reason="整改阻塞")
        self.assertEqual(len(self.preview()), 2)
        for status in ("paused", "completed"):
            self.a.status = status
            self.a.save()
            active = self.get(scope="all", filter="pending")
            archived = self.get(scope="all", archived=1)
            self.assertEqual([r["project_ids"] for r in active if r["item_kind"] != "todo"], [[self.b.pk]])
            self.assertEqual([r["project_ids"] for r in archived], [[self.a.pk]])
            self.assertEqual(self.get("/api/analytics")["remediation"]["total"], 1)
            self.assertCountEqual([r["project_id"] for r in self.preview()], [self.b.pk, self.p.pk])
            self.assertEqual(len(self.board()["blocked"]), 2)
        self.b.deleted_at = self.now
        self.b.save()
        self.assertEqual([r["title"] for r in self.get()], ["普通"])
        self.assertEqual([r["title"] for r in self.get(archived=1)], ["整改"])
        self.assertEqual(self.get("/api/analytics")["remediation"]["total"], 0)
        self.assertEqual([r["project_id"] for r in self.preview()], [self.p.pk])
        self.assertEqual(len(self.board()["blocked"]), 1)

    def test_ended_requirements_follow_assignment_and_plan_changes_at_the_same_task_id(self):
        ordinary = self.task(pk=1001, end_date=self.today - timedelta(days=1))
        fix = self.fix(pk=1001, due_date=self.today)
        meeting = Meeting.objects.create(
            title="共享任务", host=self.me, kind="week", status="live", start_date=self.today, end_date=self.today,
            agenda=[{"project_id": p.pk, "minutes": 5} for p in (self.p, self.a, self.b)],
        )
        path = f"/api/meetings/{meeting.pk}"
        version = 1
        for p, task, kind in ((self.p, ordinary, "todo"), (self.b, fix, "short_remediation")):
            detail = self.change(path + "/report", "post", project_id=p.pk, version=version, report_version=0,
                                 conclusion=p.name + "要求")
            detail = self.change(path + "/conclusion-links", "post", project_id=p.pk, version=detail["version"],
                                 item_kind=kind, action="link", todo_id=task.pk)
            version = detail["version"]
        self.change(path + "/end", "post", version=version)
        self.assertEqual(len(self.board()["conclusions"]), 2)
        self.change(self.pa + f"/tasks/{fix.pk}", version=1, plan="long", assignee=self.other.username)
        self.assertEqual([r["title"] for r in self.board()["conclusions"]], ["普通甲要求"])
        self.client.force_login(self.other)
        self.assertEqual([r["title"] for r in self.board()["conclusions"]], ["共享事件乙要求"])
        self.assertEqual([r["title"] for r in self.board()["long_remediation"]], ["整改"])
        self.change(self.pb + f"/tasks/{fix.pk}", version=2, done=True)
        self.assertEqual(self.board()["conclusions"], [])
        self.change(self.pa + f"/tasks/{fix.pk}", version=3, done=False)
        self.assertEqual([r["title"] for r in self.board()["conclusions"]], ["共享事件乙要求"])
        self.b.status = "paused"
        self.b.save()
        self.assertEqual(self.board()["conclusions"], [])
        self.assertEqual(len(self.board()["long_remediation"]), 1)

    def test_jira_workers_and_readback_do_not_change_local_completion_or_activity(self):
        with patch("django.utils.timezone.now", return_value=self.now - timedelta(days=20)):
            ordinary = self.task()
            queue_job(ordinary, "create")
            fix = self.fix()
            RemediationJira.objects.create(task=fix, jira_gateway=False, payload={})
        count = WorkHistory.objects.count()
        with (patch("ops.jira.execute", return_value=("QA-1", {}, "已创建")),
              patch("ops.remediation_jira.execute", return_value=("QA-2", {}, "已创建"))):
            self.assertTrue(next_job(Mock))
            self.assertTrue(next_remediation_job(Mock))
        ordinary.refresh_from_db()
        queue_job(ordinary, "update")
        with patch("ops.jira.execute", return_value=("QA-1", {}, "已更新")):
            self.assertTrue(next_job(Mock))
        client = Mock()
        client.read.return_value = {
            "status": {"name": "远端已完成"}, "assignee": {"name": "external", "displayName": "远端经办人"},
        }
        refresh_statuses(client)
        self.assertEqual(client.read.call_count, 2)
        self.assertEqual(WorkHistory.objects.count(), count)
        rows = self.get()
        self.assertEqual({r["jira_key"] for r in rows}, {"QA-1", "QA-2"})
        for row in rows:
            self.assertEqual((row["status"], row["assignee"]), ("open", self.me.username))
            self.assertEqual((row["jira_status"], row["jira_assignee_name"]), ("远端已完成", "远端经办人"))
        data = self.health()
        self.assertEqual([data[p.pk]["days_since_update"] for p in (self.p, self.a, self.b)], [20, 20, 20])
        self.assertEqual(len(self.board()["pending"]), 2)
        # In contrast, the confirmed deletion of a task changes the actual project data.
        ordinary.refresh_from_db()
        queue_job(ordinary, "delete")
        with patch("ops.jira.execute", return_value=("QA-1", {}, "")):
            self.assertTrue(next_job(Mock))
        self.assertTrue(WorkHistory.objects.filter(kind="todo", record_id=ordinary.pk).latest("pk").snapshot["deleted"])
        self.assertEqual(self.health()[self.p.pk]["days_since_update"], 0)
        self.assertEqual([r["title"] for r in self.board()["pending"]], ["整改"])

    @with_local_jira
    def test_ordinary_and_remediation_jira_errors_clear_after_worker_retry(self):
        ordinary = self.task(pk=3001, end_date=self.today)
        queue_job(ordinary, "create")
        fix = self.fix(pk=3001, due_date=self.today + timedelta(days=3))
        RemediationJira.objects.create(task=fix, jira_gateway=False,
                                       payload={"project_id": self.a.pk, "assignee": self.me.username})
        with (patch("ops.jira.execute", side_effect=JiraError("模拟失败")),
              patch("ops.remediation_jira.execute", side_effect=JiraError("待核实", True))):
            self.assertTrue(next_job(Mock))
            self.assertTrue(next_remediation_job(Mock))
        errors = self.get(scope="team", filter="jira_error")
        self.assertEqual({r["sync_state"] for r in errors}, {"failed", "uncertain"})
        self.assertCountEqual([r["title"] for r in self.board()["jira_error"]], ["普通", "整改"])
        self.assertEqual([r[3] for r in self.export(scope="team", filter="jira_error")], [r["title"] for r in errors])
        self.assertCountEqual([r["title"] for r in self.preview("due_soon_todo")], ["普通", "整改"])
        self.assertTrue(all("Jira" in " ".join(p["health_reasons"]) for p in self.health().values()))
        self.change("/api/jira/retry", "post", 202, todo_ids=[ordinary.pk])
        self.change(self.pa + f"/tasks/{fix.pk}/jira", "post", 202, retry=True)
        self.assertEqual([r["sync_state"] for r in self.get()], ["queued", "queued"])
        with (patch("ops.jira.execute", return_value=("QA-1", {}, "已核实")),
              patch("ops.remediation_jira.execute", return_value=("QA-2", {}, "已核实"))):
            self.assertTrue(next_job(Mock))
            self.assertTrue(next_remediation_job(Mock))
        self.assertEqual(self.board()["jira_error"], [])
        self.assertEqual({r["jira_key"] for r in self.get()}, {"QA-1", "QA-2"})
        self.assertTrue(all("Jira" not in " ".join(p["health_reasons"]) for p in self.health().values()))
