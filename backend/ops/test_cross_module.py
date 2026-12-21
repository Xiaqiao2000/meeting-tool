"""Regression coverage for boundaries between projects, meetings and incident handling."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch

from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from .incident_collector import store_incident
from .jira import refresh_gateway_statuses, refresh_statuses
from .test_jira_fixture import with_local_jira
from .models import (
    Audit, Incident, JiraJob, Meeting, Milestone, Person, Project, ProjectGroup,
    RemediationJira, RemediationTask, Todo,
)


class CrossModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.sre = Person.objects.create(username="oncall", role="sre")
        cls.member = Person.objects.create(username="operator")
        cls.other = Person.objects.create(username="other")
        cls.project = Project.objects.create(name="日常跟进", reporter=cls.sre)
        cls.project.followers.add(cls.member, cls.other)
        cls.stage = Milestone.objects.create(project=cls.project, title="验收")
        group = ProjectGroup.objects.get(kind="events")
        cls.a, cls.b = [
            Project.objects.create(name=name, reporter=cls.sre, group=group, event_system_ids=["APP"])
            for name in ("业务一", "业务二")
        ]
        for project in (cls.a, cls.b):
            project.followers.add(cls.member, cls.other)
        store_incident("APP", [cls.a.pk, cls.b.pk], "APP-5", {"reason": "联动检查"})
        cls.ea, cls.eb = cls.a.events.get(), cls.b.events.get()
        cls.base = f"/api/projects/{cls.a.pk}/events/{cls.ea.pk}"
        cls.tasks = cls.base + "/remediation/tasks"
        cls.today = timezone.localdate()

    def setUp(self):
        self.client.force_login(self.sre)

    def write(self, path, data, *, method="post", expected=200):
        response = getattr(self.client, method)(path, data, content_type="application/json")
        self.assertEqual(response.status_code, expected, response.content[:300])
        return response.json() if response.content else None

    def new_task(self, **extra):
        data = {"assignee": self.member.username, "title": "复核", "plan": "short", **extra}
        return self.write(self.tasks, data, expected=201)["id"]

    def test_reserved_admin_is_protected_in_remediation(self):
        self.write(self.base + "/remediation", {"version": 0, "owner": "admin"}, method="patch", expected=403)
        self.write(self.tasks, {"assignee": "admin", "title": "复核", "plan": "long"}, expected=403)
        pk = self.new_task()
        self.write(f"{self.tasks}/{pk}", {"version": 1, "assignee": "admin"}, method="patch", expected=403)
        self.assertEqual(RemediationTask.objects.get().assignee, self.member)

    def test_deactivation_checks_shared_work_and_reopening_checks_assignee(self):
        pk = self.new_task()
        self.a.deleted_at = timezone.now()
        self.a.save()
        self.client.force_login(self.admin)
        path = f"/api/projects/{self.b.pk}/events/{self.eb.pk}/remediation/tasks/{pk}"
        self.write("/api/people/operator", {"active": False}, method="patch", expected=409)
        self.write(path, {"version": 1, "done": True}, method="patch")
        self.write("/api/people/operator", {"active": False}, method="patch")
        self.write(path, {"version": 2, "done": False}, method="patch", expected=409)
        self.write(path, {"version": 2, "done": False, "assignee": "other"}, method="patch")

    def test_first_fill_cannot_overwrite_newer_collector_fields(self):
        from .events import occurrence

        def collect_while_editing(value):
            store_incident("APP", [self.b.pk], "APP-5", {"reason": "采集已刷新"})
            return occurrence(value)

        data = {"version": 1, "occurred_at": f"{self.today}T09:00:00+08:00"}
        with patch("ops.events.occurrence", side_effect=collect_while_editing):
            self.write(self.base, data, method="patch", expected=409)

    def test_filling_time_updates_all_links_and_later_collection(self):
        data = {"version": 1, "occurred_at": f"{self.today}T09:00:00+08:00"}
        self.write(self.base, data, method="patch")
        self.eb.refresh_from_db()
        self.assertIsNotNone(self.eb.occurred_at)
        self.assertEqual(self.eb.version, 2)
        self.assertEqual(Incident.objects.get().occurred_at, self.eb.occurred_at)
        self.write(f"/api/projects/{self.b.pk}/events/{self.eb.pk}", data, method="patch", expected=409)
        extra = Project.objects.create(group=self.a.group, reporter=self.sre, name="后加入", event_system_ids=["APP"])
        store_incident("APP", [extra.pk], "APP-5", {"reason": "自动更新"})
        self.assertEqual(extra.events.get().occurred_at, self.eb.occurred_at)
        params = {"start_date": self.today, "end_date": self.today}
        preview = self.client.get("/api/meetings/preview", params).json()
        self.assertEqual(len(preview["projects"]), 3)
        self.assertTrue(all(p["meeting_events"][0]["reasons"] == ["本期发生"] for p in preview["projects"]))

    def test_live_empty_milestone_and_completed_block_in_minutes(self):
        meeting = Meeting.objects.create(title="会中核对", host=self.other, kind="week", status="live",
            start_date=self.today, end_date=self.today, agenda=[{"project_id": self.project.pk, "minutes": 5}])
        path = f"/api/meetings/{meeting.pk}"
        self.client.force_login(self.other)
        created = self.write("/api/milestones", {"meeting_id": meeting.pk, "project_id": self.project.pk,
                                                "title": "现场新建"}, expected=201)
        project = self.client.get(path).json()["projects"][0]
        self.assertIn(created["id"], [m["id"] for m in project["milestones"]])
        Todo.objects.create(milestone=self.stage, assignee=self.member, title="已恢复", status="done",
                            completed_at=timezone.now(), block_reason="此前被阻塞")
        self.write(path + "/end", {"version": 1})
        for edition in ("execution", "km"):
            minutes = self.client.get(path + "/minutes", {"edition": edition}).json()
            self.assertIn("已恢复", str(minutes))
            self.assertNotIn("此前被阻塞", str(minutes))

    def test_shared_remediation_rechecks_jira_once_and_keeps_local_completion(self):
        task_id = self.new_task()
        job = RemediationJira.objects.create(task_id=task_id, state="synced", jira_gateway=True,
                                            jira_key="APP-100", payload={"project_id": self.a.pk})
        fields = {"jira_status": "已关闭", "jira_assignee_account": "other", "jira_assignee_name": "新经办人"}
        with patch("ops.jira.issue_status", return_value=fields) as read:
            refresh_gateway_statuses()
            read.assert_called_once_with(job.jira_key)
        job.refresh_from_db()
        self.assertEqual(job.jira_status, "已关闭")
        self.assertFalse(job.task.done)

    def test_local_jira_refresh_includes_shared_remediation_and_isolates_bad_status(self):
        todo = Todo.objects.create(milestone=self.stage, title="跟进", assignee=self.member,
                                   jira_key="DEV-1", jira_status="处理中")
        job = RemediationJira.objects.create(task_id=self.new_task(), state="synced", jira_gateway=False, jira_key="DEV-2",
                                            payload={"project_id": self.a.pk})
        client = Mock()
        client.read.side_effect = lambda key, label: {"status": {"name": None if key == "DEV-1" else "已处理"}}
        refresh_statuses(client)
        self.assertEqual(client.read.call_count, 2)
        job.refresh_from_db()
        todo.refresh_from_db()
        self.assertEqual((todo.jira_status, job.jira_status, job.task.done), ("处理中", "已处理", False))

    def test_resolved_admin_cannot_be_assigned_using_mysql_username_alias(self):
        self.project.followers.add(self.admin)
        alias = "ádmin"
        self.assertIn(self.client.post("/api/milestones", {
            "project_id": self.project.pk, "title": "新节点", "assignee": alias,
        }, content_type="application/json").status_code, [400, 403])
        self.assertIn(self.client.post("/api/todos", {
            "milestone_id": self.stage.pk, "title": "新任务", "assignee": alias,
        }, content_type="application/json").status_code, [400, 403])
        self.assertFalse(Todo.objects.exists())

    def test_failed_create_retry_cannot_send_to_removed_member(self):
        todo = Todo.objects.create(milestone=self.stage, title="跟进", assignee=self.member,
                                   jira_gateway=True, sync_state="failed")
        job = JiraJob.objects.create(action="create", todo=todo, state="failed",
                                     payload={"jira_assignee": self.other.username})
        self.project.followers.remove(self.other)
        result = self.write("/api/jira/retry", {"todo_ids": [todo.pk]}, expected=202)
        self.assertEqual(result[0]["state"], "failed")
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")
        self.assertFalse(Audit.objects.filter(action="jira_retry").exists())

    def test_shared_retry_cannot_bypass_deleted_origin(self):
        task_id = self.new_task()
        job = RemediationJira.objects.create(task_id=task_id, state="failed", jira_gateway=True,
            payload={"project_id": self.a.pk, "jira_assignee": self.member.username})
        self.a.deleted_at = timezone.now()
        self.a.save()
        url = f"/api/projects/{self.b.pk}/events/{self.eb.pk}/remediation/tasks/{task_id}/jira"
        self.write(url, {"retry": True}, expected=409)
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")

    def test_person_import_preserves_mobile_on_whitespace(self):
        self.member.push_mobile = "13000002003"
        self.member.save()
        self.write("/api/people/import", {"people": [{"id": "operator", "name": "值班", "mobile": "  "}]})
        self.member.refresh_from_db()
        self.assertTrue(self.member.push_mobile)

    def test_project_event_totals_match_detail_with_a_later_event_outside_range(self):
        first = timezone.now() - timedelta(days=5)
        store_incident("APP", [self.a.pk], "APP-6", {"reason": "当期", "occurred_at": first})
        store_incident("APP", [self.a.pk], "APP-7", {"reason": "以后", "occurred_at": timezone.now()})
        day = str(timezone.localdate(first))
        params = {"event_start_date": day, "event_end_date": day}
        rows = self.client.get("/api/projects", params).json()
        target = next(p for p in rows if p["id"] == self.a.pk)
        self.assertEqual(target["event_count"], 1)
        self.assertTrue(target["last_occurred_at"].startswith(day))
        self.assertEqual(next(p for p in rows if p["id"] == self.b.pk)["event_count"], 0)
        self.assertEqual(self.client.get(f"/api/projects/{self.a.pk}").json()["event_count"], 3)
        self.assertEqual(self.client.get("/api/projects", {**params, "event_start_date": str(self.today)}).status_code, 400)

    def test_collected_is_recovered_without_fictitious_time_or_human_activity(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from .models import RemediationDay

        for project, link in ((self.a, self.ea), (self.b, self.eb)):
            prefix = f"/api/projects/{project.pk}"
            row = self.client.get(prefix + "/remediations").json()[0]
            detail = self.client.get(f"{prefix}/events/{link.pk}/remediation").json()
            for obj in (row, detail):
                self.assertIs(obj["recovered"], True)
                self.assertIsNone(obj["recovered_at"])
            self.assertEqual(detail["version"], 0)
            book = load_workbook(BytesIO(self.client.get(prefix + "/export").content))
            headers, values = list(book["整改方案"].values)
            plan = dict(zip(headers, values))
            self.assertNotIn("业务恢复状态", plan)
            self.assertNotIn("业务恢复时间", plan)
        path = self.base + "/remediation"
        self.write(path, {"version": 0, "recovered": False}, method="patch", expected=400)
        unchanged = self.write(path, {"version": 0, "recovered": True}, method="patch")
        self.assertEqual(unchanged["version"], 0)
        self.assertFalse(RemediationDay.objects.exists())
        self.assertFalse(Audit.objects.filter(object_type="EventRemediation").exists())
        store_incident("APP", [self.a.pk], "APP-5", {"reason": "重采", "occurred_at": timezone.now()})
        self.new_task()
        meeting = Meeting.objects.create(title="例会", host=self.sre, kind="week", status="live",
            start_date=self.today, end_date=self.today, agenda=[{"project_id": self.a.pk, "minutes": 5}])
        path = f"/api/meetings/{meeting.pk}"
        frozen = self.write(path + "/end", {"version": 1})
        event = frozen["projects"][0]["meeting_events"][0]
        self.assertNotIn("recovered_at", event)
        self.assertEqual((event["done"], event["total"]), (0, 1))
        for edition in ("execution", "km"):
            text = str(self.client.get(path + "/minutes", {"edition": edition}).json())
            self.assertIn("整改待办 0/1", text)
            self.assertNotIn("业务已恢复", text)
            self.assertNotIn("业务处置中", text)
        # Keep the historical snapshot intact without generating obsolete labels from it.
        event["recovered_at"] = None
        Meeting.objects.filter(pk=meeting.pk).update(snapshot=frozen)
        self.assertNotIn("业务处置中", str(self.client.get(path + "/minutes").json()))
        meeting.refresh_from_db()
        self.assertEqual(meeting.snapshot, frozen)

    def test_manual_recovery_remains_reversible(self):
        item = self.write(f"/api/projects/{self.a.pk}/events", {
            "title": "手工登记", "description": "故障", "occurred_at": timezone.now().isoformat()
        }, expected=201)
        path = f"/api/projects/{self.a.pk}/events/{item['id']}/remediation"
        self.assertIs(self.client.get(path).json()["recovered"], False)
        for i, flag in enumerate((True, False)):
            result = self.write(path, {"version": i, "recovered": flag}, method="patch")
            self.assertEqual((result["recovered"], bool(result["recovered_at"])), (flag, flag))

    def test_manual_preview_detects_recipient_or_content_change_and_replays_once(self):
        from uuid import uuid4
        from .models import SummaryPushRun

        rule = self.write("/api/push/rules", {"name": "周报", "group_id": "local"}, expected=201)
        path = f"/api/push/rules/{rule['id']}"
        self.sre.push_mobile = "13000002008"
        self.sre.save()
        with patch.dict("os.environ", OPS_ROBOT_URL="http://robot.invalid/send"), \
             patch("ops.summary_push.send_text", return_value=True) as transport:
            preview = self.client.get(path + "/preview").json()
            data = {"version": 1, "request_id": str(uuid4()), "preview_key": preview.get("preview_key", "")}
            self.sre.push_mobile = "13000002009"
            self.sre.save()
            self.write(path + "/send", data, expected=409)
            self.assertFalse(SummaryPushRun.objects.exists())
            data["preview_key"] = self.client.get(path + "/preview").json()["preview_key"]
            self.project.name = "改名"
            self.project.save()
            self.write(path + "/send", data, expected=409)
            transport.assert_not_called()
            data["preview_key"] = self.client.get(path + "/preview").json()["preview_key"]
            sent = self.write(path + "/send", data)
            self.sre.push_mobile = ""
            self.sre.save()
            self.assertEqual(self.write(path + "/send", data)["id"], sent["id"])
            transport.assert_called_once()

    def test_contact_update_survives_stale_person_editor(self):
        self.client.force_login(self.admin)
        self.write("/api/push/contacts/oncall", {"previous_mobile": "", "mobile": "13000002008"}, method="put")
        self.write("/api/people/oncall", {"previous_mobile": "", "mobile": "13000002009", "name": "旧页面"},
                   method="patch", expected=409)
        self.sre.refresh_from_db()
        self.assertEqual(self.sre.push_mobile, "13000002008")
        self.assertNotEqual(self.sre.first_name, "旧页面")

    def test_summary_time_matches_latest_change_and_is_consistent_across_lists(self):
        path = f"/api/projects/{self.project.pk}/summaries"
        item = self.write(path, {"start_date": str(self.today), "end_date": str(self.today),
                                "progress": "处理中"}, expected=201)
        self.write(f"{path}/{item['id']}", {"version": 1, "progress": "完成"}, method="patch")
        updated = Audit.objects.get(object_type="ProjectSummary", action="update").at.isoformat()
        for url in ("/api/summaries", path):
            self.assertEqual(self.client.get(url).json()[0]["updated_at"], updated)

    def test_inactive_original_assignee_can_be_completed_but_not_reopened(self):
        task_id = self.new_task()
        t = Todo.objects.create(milestone=self.stage, assignee=self.member, title="历史任务")
        Person.objects.filter(pk=self.member.pk).update(is_active=False)
        for path, change in ((f"/api/todos/{t.pk}", {"status": "done"}),
                             (f"{self.tasks}/{task_id}", {"done": True})):
            self.write(path, {"version": 1, "assignee": "operator", **change}, method="patch")
        self.write(f"/api/todos/{t.pk}", {"version": 2, "status": "open"}, method="patch", expected=400)
        self.write(f"{self.tasks}/{task_id}", {"version": 2, "done": False}, method="patch", expected=409)

    @with_local_jira
    def test_batch_rechecks_role_between_rows(self):
        from .projects import queue_job
        items = [Todo.objects.create(milestone=self.stage, title=title, assignee=self.member)
                 for title in ("第一条", "第二条")]

        def revoke(*args, **kwargs):
            job = queue_job(*args, **kwargs)
            Person.objects.filter(pk=self.sre.pk).update(role="member")
            return job

        with patch("ops.jira.queue_job", side_effect=revoke):
            result = self.write("/api/jira/submit", {"todo_ids": [t.pk for t in items]}, expected=202)
        self.assertEqual([row["state"] for row in result], ["queued", "failed"])
        self.assertEqual(JiraJob.objects.get().todo_id, items[0].pk)

    def test_host_cannot_use_event_agenda_to_edit_historical_ordinary_task(self):
        stage = Milestone.objects.create(project=self.a, title="旧里程碑")
        todo = Todo.objects.create(milestone=stage, assignee=self.member, title="历史待办")
        host = Person.objects.create(username="observer")
        meeting = Meeting.objects.create(host=host, kind="week", status="live", title="例会",
            start_date=self.today, end_date=self.today, agenda=[{"project_id": self.a.pk, "minutes": 5}])
        self.client.force_login(host)
        self.write(f"/api/todos/{todo.pk}", {"version": 1, "meeting_id": meeting.pk, "title": "越权修改"},
                   method="patch", expected=403)
        todo.refresh_from_db()
        self.assertEqual(todo.title, "历史待办")

    def test_sdk_remote_reassignment_blocks_previous_assignee_before_transition(self):
        from unittest.mock import Mock
        from .jira import execute
        from .jira_client import JiraError
        todo = Todo.objects.create(milestone=self.stage, title="转交", assignee=self.member, jira_key="TEST-9",
            jira_baseline={"summary": "转交", "description": "", "assignee": {"name": "operator"}})
        client = Mock()
        client.read.return_value = {"summary": "转交", "description": "", "assignee": {"name": "other"},
                                    "status": {"name": "open"}}
        job = JiraJob.objects.create(todo=todo, action="update",
                                    payload={"title": "转交", "description": "", "transition": "done"})
        with self.assertRaises(JiraError):
            execute(job, client)
        client.transition.assert_not_called()

    def test_malformed_dates_do_not_create_records_or_raise_server_errors(self):
        for value in ("0001-01-01", "20261211", "2026-W50-5"):
            with self.subTest(value=value):
                self.write("/api/projects", {"name": "非法周期", "followers": ["operator"], "start_date": value},
                           expected=400)
        self.assertFalse(Project.objects.filter(name="非法周期").exists())

class ConcurrentSharedTimeTests(TransactionTestCase):
    def test_one_first_fill_for_two_project_links(self):
        owner = Person.objects.create(username="oncall", role="sre")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        projects = [Project.objects.create(name=n, group=group, reporter=owner, event_system_ids=["APP"])
                    for n in ("入口一", "入口二")]
        store_incident("APP", [p.pk for p in projects], "APP-5", {"reason": "共享事件"})
        paths = [f"/api/projects/{p.pk}/events/{p.events.get().pk}" for p in projects]
        self.client.force_login(owner)
        barrier = Barrier(2)

        def fill(index):
            try:
                client = Client()
                client.cookies = self.client.cookies.copy()
                data = {"version": 1, "occurred_at": f"2026-06-01T0{index}:00:00+08:00"}
                barrier.wait(timeout=10)
                return client.patch(paths[index], data, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(fill, range(2)))
        self.assertCountEqual(results, [200, 409])
        value = Incident.objects.get().occurred_at
        self.assertEqual(timezone.localtime(value).hour, results.index(200))
        for project in projects:
            row = project.events.get()
            self.assertEqual((row.occurred_at, row.version), (value, 2))
