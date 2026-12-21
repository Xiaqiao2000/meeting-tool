"""Regression cases for changes across requests, membership and older snapshots."""
import os
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone

from .incident_collector import store_incident, store_rows
from .jira import next_job, refresh_statuses
from .jira_client import JiraError
from .jira_permissions import can_manage_jira
from .test_jira_fixture import with_local_jira
from .models import (
    Audit, Incident, JiraJob, Meeting, Milestone, Person, Project, ProjectGroup, RemediationJira, RemediationTask, Todo,
)
from .read import meeting_detail
from .remediation_jira import next_remediation_job


class SecondReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sre = Person.objects.create(username="review", role="sre")
        cls.member = Person.objects.create(username="owner")
        cls.peer = Person.objects.create(username="peer")
        cls.project = Project.objects.create(name="常规项目", reporter=cls.sre)
        cls.project.followers.add(cls.member, cls.peer)
        cls.ms = Milestone.objects.create(project=cls.project, title="实施")
        cls.events = Project.objects.create(name="事件项目", group=ProjectGroup.objects.get(kind="events"),
                                            reporter=cls.sre, event_system_ids=["PAY"])
        cls.events.followers.add(cls.member, cls.peer)
        cls.today = timezone.localdate()

    def setUp(self):
        self.client.force_login(self.sre)

    def write(self, path, data, *, method="post"):
        return getattr(self.client, method)("/api/" + path, data, content_type="application/json")

    def meeting(self, **extra):
        return Meeting.objects.create(host=self.sre, title="本期复核", kind="week",
            start_date=self.today, end_date=self.today, agenda=[{"project_id": self.project.pk, "minutes": 5}], **extra)

    @patch.dict(os.environ, {"OPS_INCIDENT_QUERY_URL": "http://127.0.0.1:1/local-only"})
    def test_collection_rechecks_actor_after_upstream_wait(self):
        for change in ({"role": "member"}, {"is_active": False}):
            def receive(*args):
                Person.objects.filter(pk=self.sre.pk).update(**change)
                return [{"jiraKey": "PAY-55", "eventReason": "上游返回时权限已变更"}]

            with self.subTest(change=change), patch("ops.incident_collector.request_incidents", side_effect=receive):
                res = self.write(f"projects/{self.events.pk}/events/collect", {
                    "system_id": "PAY", "start_time": "2026-12-03T00:00", "end_time": "2026-12-04T00:00",
                })
                Person.objects.filter(pk=self.sre.pk).update(is_active=True, role="sre")
                self.assertEqual(res.status_code, 403)
                self.assertFalse(Incident.objects.exists())
                self.assertFalse(Audit.objects.filter(action="collect").exists())

    def test_missing_old_snapshot_does_not_break_live_meeting_or_create_empty_minutes(self):
        old = self.meeting(status="ended", ended_at=timezone.now())
        current = self.meeting(status="live")
        self.assertIsNone(meeting_detail(current)["review"]["meeting_id"])
        self.assertEqual(self.client.get(f"/api/meetings/{old.pk}").status_code, 409)
        self.assertEqual(self.client.get(f"/api/meetings/{old.pk}/minutes").status_code, 409)
        self.assertEqual(self.write(f"meetings/{current.pk}/end", {"version": 1}).status_code, 200)

    def test_legacy_text_record_ids_link_to_current_todo_and_keep_original_snapshot(self):
        todo = Todo.objects.create(milestone=self.ms, title="跨周工作", assignee=self.member)
        original = self.meeting(status="live")
        frozen = meeting_detail(original)
        frozen["projects"][0]["todos"][0]["id"] = str(todo.pk)
        Meeting.objects.filter(pk=original.pk).update(status="ended", ended_at=timezone.now(), snapshot=frozen)
        Todo.objects.filter(pk=todo.pk).update(status="done", completed_at=timezone.now())
        current = self.meeting(status="live")
        items = meeting_detail(current)["review"]["items"]
        self.assertEqual((items[0]["status"], items[0]["current_status"]), ("open", "done"))
        original.refresh_from_db()
        self.assertEqual(original.snapshot, frozen)

    def test_invalid_datetime_in_collection_skips_bad_row_only(self):
        rows = [{"jiraKey": "PAY-1", "time": "0001-01-01T00:00:00+08:00"},
                {"jiraKey": "PAY-2", "time": "2026-12-06T10:00:00+08:00"}]
        counts = store_rows(rows, "PAY", [self.events.pk])
        self.assertEqual((counts["skipped"], counts["added"]), (1, 1))
        self.assertEqual(self.events.events.get().incident.jira_key, "PAY-2")

    def test_sdk_poll_reflects_transfer_then_unassignment_without_changing_write_baseline(self):
        baseline = {"summary": "跟进", "description": "", "assignee": {"name": "owner"}}
        todo = Todo.objects.create(milestone=self.ms, title="跟进", assignee=self.member,
                                   jira_key="DEV-1", jira_baseline=baseline, sync_state="synced")
        client = Mock()
        for actor in ({"name": "peer", "displayName": "新经办人"}, None):
            client.read.return_value = {"status": {"name": "核对中"}, "assignee": actor}
            refresh_statuses(client)
            todo.refresh_from_db()
            self.assertEqual(todo.jira_baseline, baseline)
            self.assertEqual(todo.assignee_id, self.member.pk)
            self.assertFalse(can_manage_jira(self.member, todo, self.project))
            self.assertEqual(can_manage_jira(self.peer, todo, self.project), bool(actor))
            row = self.client.get(f"/api/todos/{todo.pk}").json()
            self.assertEqual(row["jira_assignee_account"], "peer" if actor else "")

    def test_failed_remediation_sdk_retry_cannot_target_inactive_former_assignee(self):
        store_incident("PAY", [self.events.pk], "PAY-6", {"reason": "验收"})
        event = self.events.events.get()
        task = RemediationTask.objects.create(remediation=event.incident.remediation, plan="short",
                                              title="已转交", assignee=self.peer)
        job = RemediationJira.objects.create(task=task, state="failed", jira_gateway=False,
                                             payload={"assignee": self.member.username, "project_id": self.events.pk})
        Person.objects.filter(pk=self.member.pk).update(is_active=False)
        url = f"projects/{self.events.pk}/events/{event.pk}/remediation/tasks/{task.pk}/jira"
        self.assertIn(self.write(url, {"retry": True}).status_code, (400, 409))
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")

    def test_type_changes_keep_open_tasks_reachable_and_completed_history_intact(self):
        task = Todo.objects.create(milestone=self.ms, title="未收尾", assignee=self.member)
        uri = f"projects/{self.project.pk}"
        values = {"version": 1, "group_id": self.events.group_id}
        self.assertEqual(self.write(uri, values, method="patch").status_code, 409)
        Todo.objects.filter(pk=task.pk).update(status="done", completed_at=timezone.now(), sync_state="queued")
        self.assertEqual(self.write(uri, values, method="patch").status_code, 409)
        Todo.objects.filter(pk=task.pk).update(sync_state="synced")
        self.assertEqual(self.write(uri, values, method="patch").status_code, 200)
        self.assertEqual(self.write(uri, {"version": 2, "group_id": None}, method="patch").status_code, 200)
        self.assertEqual(self.client.get("/api/" + uri).json()["todos"][0]["id"], task.pk)

    def test_changing_the_last_event_project_cannot_hide_unfinished_shared_work(self):
        second = Project.objects.create(name="共享入口", reporter=self.sre, group=self.events.group, event_system_ids=["PAY"])
        store_incident("PAY", [self.events.pk, second.pk], "PAY-30", {"reason": "跨项目"})
        case = self.events.events.get().incident.remediation
        task = RemediationTask.objects.create(remediation=case, title="整改中", assignee=self.member)
        def switch(project):
            return self.write(f"projects/{project.pk}", {"version": 1, "group_id": None}, method="patch").status_code
        self.assertEqual(switch(second), 200)
        self.assertEqual(switch(self.events), 409)
        task.done = True
        task.save()
        self.assertEqual(switch(self.events), 200)

    def test_contact_and_remediation_audit_identify_people_and_acting_project(self):
        mobile = "13000002001"
        res = self.write("push/contacts/review", {"mobile": mobile, "previous_mobile": ""}, method="put")
        self.assertEqual(res.status_code, 200)
        audit = Audit.objects.get(action="push_contact")
        self.assertEqual(audit.after.get("id"), self.sre.username)
        self.assertNotIn(mobile, str(audit.after))
        store_incident("PAY", [self.events.pk], "PAY-31", {"reason": "审核"})
        event = self.events.events.get()
        uri = f"projects/{self.events.pk}/events/{event.pk}/remediation"
        self.assertEqual(self.write(uri, {"short_plan": "检查", "version": 0}, method="patch").status_code, 200)
        item = self.write(uri + "/tasks", {"plan": "short", "title": "确认", "assignee": "owner"}).json()
        self.assertEqual(self.write(uri + f'/tasks/{item["id"]}', {"version": 1}, method="delete").status_code, 204)
        entries = Audit.objects.filter(object_type__in=("EventRemediation", "RemediationTask"))
        self.assertEqual(entries.count(), 3)
        for entry in entries:
            self.assertEqual((entry.after or entry.before).get("project_id"), self.events.pk)
            self.assertNotIn("recovered", str([entry.before, entry.after]))

    def test_invalid_local_or_utc_dates_are_rejected_before_database_write(self):
        payload = {"kind": "week", "start_date": str(self.today), "end_date": str(self.today + timedelta(days=1)),
                   "attendees": ["owner"]}
        for date in ("0999-12-31T00:00:00Z", "1000-01-01T00:01:00+08:00", "9999-12-31T23:59:59Z", []):
            with self.subTest(date=date):
                self.assertEqual(self.write("meetings", {**payload, "scheduled_at": date}).status_code, 400)
        self.assertFalse(Meeting.objects.exists())

    def sdk_task(self, **fields):
        todo = Todo.objects.create(milestone=self.ms, title="测试建单", assignee=self.member, sync_state="queued")
        job = JiraJob.objects.create(todo=todo, action="create",
            payload={"title": todo.title, "description": "", "assignee": "owner", **fields})
        mock = Mock()
        mock.config = {}
        mock.find.return_value = None
        mock.create.return_value = "SDK-9"
        mock.read.return_value = {"summary": todo.title, "assignee": {"name": "owner"}, "status": {"name": "处理中"}}
        return todo, job, mock

    @with_local_jira
    def test_create_followed_by_failed_transition_never_recreates_a_confirmed_issue(self):
        todo, job, client = self.sdk_task(transition="done")
        client.transition.side_effect = JiraError("转换失败")
        self.assertTrue(next_job(lambda: client))
        job.refresh_from_db()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(self.write(f"todos/{todo.pk}", {"version": 1}, method="delete").status_code, 409)
        self.assertEqual(self.write("jira/retry", {"todo_ids": [todo.pk]}).json()[0]["state"], "queued")
        client.find.side_effect = JiraError("查询不可用")
        self.assertTrue(next_job(lambda: client))
        job.refresh_from_db()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(self.write("jira/retry", {"todo_ids": [todo.pk]}).json()[0]["state"], "queued")
        client.find.side_effect = None
        client.find.return_value = "SDK-9"
        client.transition.side_effect = None
        self.assertTrue(next_job(lambda: client))
        todo.refresh_from_db()
        self.assertEqual((todo.jira_key, client.create.call_count), ("SDK-9", 1))

    def test_known_create_failure_local_delete_does_not_queue_remote_delete(self):
        todo, job, client = self.sdk_task()
        client.create.side_effect = JiraError("创建被明确拒绝")
        self.assertTrue(next_job(lambda: client))
        self.assertEqual(self.write(f"todos/{todo.pk}", {"version": 1, "title": "新标题"}, method="patch").status_code, 200)
        self.assertEqual(self.write(f"todos/{todo.pk}", {"version": 2}, method="delete").status_code, 204)
        todo.refresh_from_db()
        self.assertTrue(todo.deleted)
        self.assertFalse(JiraJob.objects.filter(todo=todo, state="queued").exists())
        self.assertFalse(JiraJob.objects.filter(todo=todo, action="delete").exists())
        self.assertFalse(next_job(lambda: client))
        client.request.assert_not_called()

    def test_conflicting_sdk_key_does_not_leave_running_job(self):
        Todo.objects.create(milestone=self.ms, title="原单", assignee=self.peer, jira_key="SDK-9", sync_state="synced")
        todo, job, client = self.sdk_task()
        self.assertTrue(next_job(lambda: client))
        todo.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((job.state, todo.sync_state, todo.jira_key), ("uncertain", "uncertain", None))
        self.assertEqual(Todo.objects.filter(jira_key="SDK-9").count(), 1)

    @with_local_jira
    def test_remediation_readback_failure_is_not_proof_that_no_issue_exists(self):
        store_incident("PAY", [self.events.pk], "PAY-47", {"reason": "核对回执"})
        event = self.events.events.get()
        task = RemediationTask.objects.create(remediation=event.incident.remediation, plan="long",
                                              title="整改", assignee=self.member)
        job = RemediationJira.objects.create(task=task, state="queued", jira_gateway=False, verify_only=True,
            payload={"title": task.title, "description": "", "assignee": "owner", "project_id": self.events.pk})
        client = Mock()
        client.find.side_effect = JiraError("服务不可用")
        self.assertTrue(next_remediation_job(lambda: client))
        job.refresh_from_db()
        self.assertEqual(job.state, "uncertain")
        uri = f"projects/{self.events.pk}/events/{event.pk}/remediation/tasks/{task.pk}"
        self.assertEqual(self.write(uri, {"version": 1}, method="delete").status_code, 409)
        self.assertEqual(self.write(uri + "/jira", {"retry": True}).json()["state"], "queued")
        client.find.side_effect = None
        client.find.return_value = "SDK-47"
        client.read.return_value = {"summary": task.title, "assignee": {"name": "owner"}, "status": {"name": "处理中"}}
        self.assertTrue(next_remediation_job(lambda: client))
        client.create.assert_not_called()
        job.refresh_from_db()
        self.assertEqual((job.state, job.jira_key), ("synced", "SDK-47"))
        client.read.return_value["assignee"] = {"name": "peer", "displayName": "新的经办人"}
        refresh_statuses(client)
        job.refresh_from_db()
        self.assertEqual((job.jira_assignee_account, job.jira_assignee_name), ("peer", "新的经办人"))
        self.assertEqual(Audit.objects.get(action="jira_synced").after["project_id"], self.events.pk)
