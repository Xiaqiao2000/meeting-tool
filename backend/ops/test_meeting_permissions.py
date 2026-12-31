from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import close_old_connections, connections, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from .test_jira_fixture import with_local_jira
from .models import Audit, JiraJob, Meeting, MeetingDeletion, Milestone, Person, Project, Report, Todo
from .projects import queue_job


class MeetingHostPermissionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = Person.objects.create_user("ordinary-host")
        cls.reporter = Person.objects.create_user("reporter")
        cls.owner = Person.objects.create_user("task-owner")
        cls.successor = Person.objects.create_user("next-owner")
        cls.project = Project.objects.create(name="议程项目", reporter=cls.reporter)
        cls.project.followers.add(cls.owner, cls.successor)
        cls.milestone = Milestone.objects.create(project=cls.project, title="验收")
        cls.task = Todo.objects.create(milestone=cls.milestone, title="检查", assignee=cls.owner)
        cls.outside = Project.objects.create(name="议程外", reporter=cls.reporter)
        cls.outside_milestone = Milestone.objects.create(project=cls.outside, title="另一期")

    def setUp(self):
        self.client.force_login(self.host)
        self.meeting = self.write("post", "meetings", {
            "kind": "week", "start_date": "2026-12-04", "end_date": "2026-12-04",
            "attendees": [self.owner.username],
        }, 201)
        self.path = f"meetings/{self.meeting['id']}"

    def write(self, method, path, data, status=200):
        response = getattr(self.client, method)(f"/api/{path}", data, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:400])
        return response.json()

    def action(self, op, data=None, status=200):
        response = self.write("post", self.path + "/" + op, {
            "version": self.meeting["version"], **(data or {}),
        }, status)
        if status == 200:
            self.meeting = response
        return response

    def change_task(self, data, status=200):
        self.task.refresh_from_db()
        return self.write("patch", f"todos/{self.task.pk}", {"version": self.task.version, **data}, status)

    def test_late_meeting_keeps_completions_since_lock_and_freezes_them(self):
        now = timezone.now()
        period = timezone.localdate(now) - timedelta(days=7)
        Meeting.objects.filter(pk=self.meeting["id"]).update(start_date=period, end_date=period)
        in_period = Todo.objects.create(
            milestone=self.milestone, title="会期内完成", assignee=self.owner,
            status="done", completed_at=now - timedelta(days=7),
        )
        Todo.objects.create(
            milestone=self.milestone, title="会期外历史任务", assignee=self.owner,
            status="done", completed_at=now - timedelta(days=1),
        )

        def check(status, extra=None):
            detail = self.client.get(f"/api/{self.path}").json()
            expected = {in_period.pk: "done", self.task.pk: status, **(extra or {})}
            project = next(p for p in detail["projects"] if p["id"] == self.project.pk)
            self.assertCountEqual([(t["id"], t["status"]) for t in project["todos"]], expected.items())
            for stats in (project["stats"], project["milestones"][0]["stats"], detail["stats"]):
                self.assertEqual(stats["total"], len(expected))
                self.assertEqual(stats["done"], list(expected.values()).count("done"))

        self.action("lock")
        check("open")
        self.client.force_login(self.owner)
        self.change_task({"status": "done"})
        check("done")
        self.client.force_login(self.host)
        self.action("start")
        ctx = {"meeting_id": self.meeting["id"]}
        self.change_task({**ctx, "status": "open"})
        check("open")
        self.change_task({**ctx, "status": "done"})
        created = self.write("post", "todos", {
            **ctx, "milestone_id": self.milestone.pk, "title": "会中新增", "assignee": self.owner.username,
        }, 201)
        self.write("patch", f"todos/{created['id']}", {**ctx, "version": created["version"], "status": "done"})
        check("done", {created["id"]: "done"})
        self.action("end")
        self.client.force_login(self.owner)
        self.change_task({"status": "open"})
        check("done", {created["id"]: "done"})

    def test_active_meeting_locked_before_upgrade_uses_original_lock_time(self):
        period = timezone.localdate() - timedelta(days=7)
        meetings = Meeting.objects.filter(pk=self.meeting["id"])
        meetings.update(start_date=period, end_date=period)
        self.action("lock")
        meetings.update(agenda=[{"project_id": self.project.pk, "minutes": 5}])
        self.client.force_login(self.owner)
        self.change_task({"status": "done"})
        self.client.force_login(self.host)
        self.action("start")
        self.assertEqual(self.meeting["stats"]["done"], 1)
        self.action("end")
        self.assertEqual(self.meeting["stats"]["done"], 1)

    def test_legacy_live_without_lock_audit_keeps_new_in_meeting_completions_only(self):
        period = timezone.localdate() - timedelta(days=7)
        meetings = Meeting.objects.filter(pk=self.meeting["id"])
        meetings.update(
            status="live", start_date=period, end_date=period,
            agenda=[{"project_id": self.project.pk, "minutes": 5}],
        )
        Todo.objects.create(
            milestone=self.milestone, title="已在会期外完成", assignee=self.owner,
            status="done", completed_at=timezone.now() - timedelta(hours=1),
        )
        self.change_task({"meeting_id": self.meeting["id"], "status": "done"})
        self.action("end")
        self.assertEqual([t["id"] for t in self.meeting["projects"][0]["todos"]], [self.task.pk])
        self.assertEqual(self.meeting["stats"]["done"], 1)

    @with_local_jira
    def test_checked_jira_batch_skips_concurrent_completion_but_explicit_single_still_works(self):
        self.action("lock")
        self.action("start")
        other = Todo.objects.create(milestone=self.milestone, title="仍未完成", assignee=self.owner)
        ctx = {"meeting_id": self.meeting["id"]}
        self.client.force_login(self.owner)
        self.change_task({"status": "done"})
        self.client.force_login(self.host)
        batch = {**ctx, "todo_ids": [self.task.pk, other.pk]}
        self.write("post", "jira/submit", {**batch, "open_only": "false"}, 400)
        result = self.write("post", "jira/submit", {**batch, "open_only": True}, 202)
        self.assertEqual([r["state"] for r in result], ["failed", "queued"])
        self.assertIn("已完成", result[0]["error"])
        self.assertEqual(JiraJob.objects.get().todo_id, other.pk)
        single = {**ctx, "todo_ids": [self.task.pk]}
        result = self.write("post", "jira/submit", {**single, "open_only": True}, 202)
        self.assertEqual(result[0]["state"], "failed")
        self.assertFalse(JiraJob.objects.filter(todo=self.task).exists())
        result = self.write("post", "jira/submit", single, 202)
        self.assertEqual(result[0]["state"], "queued")
        self.assertEqual(JiraJob.objects.filter(todo=self.task).count(), 1)

    def test_meeting_conditional_read_detects_todo_change_at_same_version(self):
        self.action("lock")
        self.action("start")
        url = f"/api/{self.path}"
        first = self.client.get(url)
        tag = first["ETag"]
        same = self.client.get(url, HTTP_IF_NONE_MATCH=tag)
        self.assertEqual((same.status_code, same.content, same["ETag"]), (304, b"", tag))
        self.change_task({"meeting_id": self.meeting["id"], "status": "doing"})
        updated = self.client.get(url, HTTP_IF_NONE_MATCH=tag)
        self.assertEqual(updated.status_code, 200)
        self.assertNotEqual(tag, updated["ETag"])
        self.assertEqual(first.json()["version"], updated.json()["version"])
        self.assertEqual(updated.json()["projects"][0]["todos"][0]["status"], "doing")
        self.assertEqual(self.client.get(url, HTTP_IF_NONE_MATCH='W/' + updated["ETag"]).status_code, 304)
        self.action("end")
        self.assertEqual(self.client.get(url, HTTP_IF_NONE_MATCH=updated["ETag"]).json()["status"], "ended")
        self.client.logout()
        self.assertEqual(self.client.get(url, HTTP_IF_NONE_MATCH="*").status_code, 401)

    def test_start_meeting_directly_from_draft_and_create_immediately_live(self):
        # 1. Direct start from draft without prior lock step freezes agenda and transitions to live
        started = self.action("start")
        self.assertEqual(started["status"], "live")
        self.assertEqual(started["current_project_id"], self.project.pk)
        self.assertEqual([p["id"] for p in started["projects"]], [self.project.pk])
        # 2. Creating a meeting with start_immediately=True starts live in one atomic request
        live_created = self.write("post", "meetings", {
            "kind": "week", "start_date": "2026-12-04", "end_date": "2026-12-04",
            "attendees": [self.owner.username],
            "start_immediately": True,
        }, 201)
        self.assertEqual(live_created["status"], "live")
        self.assertEqual(live_created["current_project_id"], self.project.pk)

    def test_meeting_project_exposes_all_todos_including_out_of_period_done(self):
        old_done = Todo.objects.create(
            milestone=self.milestone,
            title="往期已完成待办",
            assignee=self.owner,
            status="done",
            completed_at=timezone.now() - timedelta(days=30),
        )
        detail = self.client.get(f"/api/{self.path}").json()
        proj = next(p for p in detail["projects"] if p["id"] == self.project.pk)
        # Period-filtered todos still exclude out-of-period done; all_todos includes every project todo
        self.assertNotIn(old_done.pk, [t["id"] for t in proj["todos"]])
        self.assertIn(old_done.pk, [t["id"] for t in proj["all_todos"]])
        self.assertIn(self.task.pk, [t["id"] for t in proj["all_todos"]])
        self.assertEqual(proj["all_stats"]["total"], 2)
        self.assertEqual(proj["all_stats"]["done"], 1)
        self.assertEqual(proj["all_milestones"][0]["stats"]["done"], 1)
        self.action("start")
        ended = self.action("end")
        ended_proj = next(p for p in ended["projects"] if p["id"] == self.project.pk)
        self.assertIn(old_done.pk, [t["id"] for t in ended_proj["all_todos"]])

    @with_local_jira
    def test_member_meeting_host_edits_only_live_agenda_then_rights_expire(self):
        self.assertEqual(self.meeting["host"], self.host.username)
        ctx = {"meeting_id": self.meeting["id"]}
        report = {"project_id": self.project.pk, "report_version": 0, "progress": "阶段验收"}
        agenda = {"items": [{"project_id": self.project.pk, "minutes": 10}]}
        self.client.force_login(self.owner)
        self.write("patch", self.path, {"version": 1, "title": "改他人会议"}, 403)
        self.action("agenda", agenda, 403)
        self.client.force_login(self.host)
        self.action("agenda", agenda)
        for stage in ("draft", "locked"):
            with self.subTest(stage=stage):
                self.assertEqual(self.meeting["status"], stage)
                self.action("report", report, 403)
                self.change_task({**ctx, "title": "提前代办"}, 403)
            if stage == "draft":
                self.action("lock")
        self.action("start")
        self.client.force_login(self.successor)
        self.action("report", report, 403)
        self.change_task({**ctx, "title": "其他参与人代办"}, 403)
        self.action("present", {"project_id": self.project.pk}, 403)
        self.client.force_login(self.host)
        self.action("present", {"project_id": self.project.pk})
        self.action("report", {
            **report, "risk": "观察一周", "conclusion": "进入验收", "submitted": True,
        })
        stored = self.meeting["projects"][0]["report"]
        self.assertEqual((stored["version"], stored["progress"], stored["risk"], stored["conclusion"]),
                         (1, "阶段验收", "观察一周", "进入验收"))
        self.action("report", {**report, "project_id": self.outside.pk}, 400)
        self.write("post", "todos", {**ctx, "milestone_id": self.outside_milestone.pk,
                                     "title": "不在议程", "assignee": self.owner.username}, 400)
        self.change_task({"title": "缺少会议上下文"}, 403)
        self.write("patch", f"projects/{self.project.pk}", {**ctx, "version": 1, "name": "改资料"}, 403)
        self.write("patch", f"milestones/{self.milestone.pk}", {**ctx, "version": 1, "title": "改节点"}, 403)
        self.write("delete", f"todos/{self.task.pk}", {**ctx, "version": 1}, 403)
        self.write("post", "todos", {**ctx, "milestone_id": self.milestone.pk,
                                     "title": "会中新增", "assignee": self.owner.username}, 201)
        result = self.change_task({**ctx, "title": "现场跟进", "assignee": self.successor.username})
        self.assertEqual(result["assignee"], self.successor.username)
        self.assertEqual(self.change_task({**ctx, "status": "done"})["status"], "done")
        self.assertEqual(self.change_task({**ctx, "status": "open"})["status"], "open")
        payload = {**ctx, "todo_ids": [self.task.pk]}
        self.assertEqual(self.write("post", "jira/submit", payload, 202)[0]["state"], "queued")
        job = JiraJob.objects.get(todo=self.task)
        self.assertEqual((job.action, job.payload["assignee"]), ("create", self.successor.username))
        job.state = "failed"
        job.save()
        self.assertEqual(self.write("post", "jira/retry", payload, 202)[0]["state"], "failed")
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")
        self.action("void", status=403)
        self.action("end")
        self.action("report", {**report, "report_version": 1, "progress": "会后编辑"}, 409)
        self.change_task({**ctx, "title": "会后改动"}, 409)
        self.change_task({"title": "脱离会议"}, 403)
        self.assertEqual(self.task.title, "现场跟进")
        self.assertEqual(self.task.assignee_id, self.successor.pk)
        self.assertEqual(Report.objects.get(project=self.project).progress, "阶段验收")
        self.assertFalse(self.client.get(f"/api/{self.path}/minutes").json()["can_revise"])

    @with_local_jira
    def test_jira_requires_current_host_and_live_undeleted_meeting(self):
        self.action("agenda", {"items": [{"project_id": self.project.pk, "minutes": 10}]})
        payload = {"todo_ids": [self.task.pk], "meeting_id": self.meeting["id"]}

        def denied(body=payload):
            self.assertEqual(self.write("post", "jira/submit", body, 202)[0]["state"], "failed")
            self.assertFalse(JiraJob.objects.exists())

        denied()
        self.action("lock")
        denied()
        self.action("start")
        denied({"todo_ids": [self.task.pk]})
        denied({**payload, "meeting_id": 999999})
        denied({**payload, "meeting_id": True})
        self.client.force_login(self.successor)
        denied()
        self.client.force_login(self.host)
        self.action("end")
        denied()
        Meeting.objects.filter(pk=payload["meeting_id"]).update(status="live")
        MeetingDeletion.objects.create(meeting_id=payload["meeting_id"])
        denied()
        self.client.force_login(self.owner)
        result = self.write("post", "jira/submit", {"todo_ids": [self.task.pk]}, 202)
        self.assertEqual(result[0]["state"], "queued")

    @patch("ops.jira.create_url_configured", return_value=True)
    @patch("ops.jira.gateway_enabled", return_value=True)
    def test_host_gateway_batch_checks_real_project_and_active_members_per_row(self, gateway, configured):
        self.action("agenda", {"items": [{"project_id": self.project.pk, "minutes": 10}]})
        self.action("lock")
        self.action("start")
        self.outside.followers.add(self.owner)
        outside = Todo.objects.create(milestone=self.outside_milestone, title="议程外", assignee=self.owner)
        ctx = {"meeting_id": self.meeting["id"], "project_id": self.project.pk}
        options = {"category": "脚本开发", "start_date": "2026-12-10", "end_date": "2026-12-11"}
        for name, fields in (("disabled", {"is_active": False}), ("pending", {"role": "pending"}),
                             ("admin", {"role": "admin"}), ("stranger", {})):
            member = Person.objects.create(username=name, **fields)
            if name != "stranger":
                self.project.followers.add(member)
            row = {str(self.task.pk): {**options, "assignee": name}}
            result = self.write("post", "jira/submit", {**ctx, "todo_ids": [self.task.pk], "options": row}, 202)
            self.assertEqual(result[0]["state"], "failed")
        self.assertFalse(JiraJob.objects.exists())
        ids = [outside.pk, self.task.pk, self.task.pk]
        payload = {**ctx, "todo_ids": ids, "options": {str(i): {**options, "assignee": self.reporter.username}
                                                       for i in ids}}
        result = self.write("post", "jira/submit", payload, 202)
        self.assertEqual([r["state"] for r in result], ["failed", "queued"])
        self.write("post", "jira/submit", payload, 202)
        job = JiraJob.objects.get()
        self.assertEqual((job.todo_id, job.payload["reporter"], job.payload["jira_assignee"]),
                         (self.task.pk, self.host.username, self.reporter.username))
        entry = Audit.objects.get(action="jira_submit")
        self.assertEqual((entry.actor, entry.after["meeting_id"], entry.after["start_date"]),
                         (self.host.username, self.meeting["id"], "2026-12-10"))
        outside.refresh_from_db()
        self.assertIsNone(outside.start_date)

    def test_host_sdk_rejects_removed_member_and_linked_job_retry(self):
        self.action("agenda", {"items": [{"project_id": self.project.pk, "minutes": 10}]})
        self.action("lock")
        self.action("start")
        self.project.followers.remove(self.owner)
        payload = {"meeting_id": self.meeting["id"], "todo_ids": [self.task.pk]}
        self.assertEqual(self.write("post", "jira/submit", payload, 202)[0]["state"], "failed")
        self.assertFalse(JiraJob.objects.exists())
        self.project.followers.add(self.owner)
        self.task.jira_key = "OPS-11"
        self.task.sync_state = "failed"
        self.task.jira_assignee_account = self.owner.username
        self.task.save()
        for action in ("update", "delete"):
            job = JiraJob.objects.create(todo=self.task, action=action, state="failed")
            for op in ("submit", "retry"):
                self.assertEqual(self.write("post", f"jira/{op}", payload, 202)[0]["state"], "failed")
            job.refresh_from_db()
            self.assertEqual(job.state, "failed")
            job.delete()

    def test_voided_live_meeting_revokes_host_writes(self):
        self.action("agenda", {"items": [{"project_id": self.project.pk, "minutes": 10}]})
        self.action("lock")
        self.action("start")
        sre = Person.objects.create_user("void-sre", role="sre")
        self.client.force_login(sre)
        self.action("void")
        self.client.force_login(self.host)
        payload = {"meeting_id": self.meeting["id"], "todo_ids": [self.task.pk]}
        self.assertEqual(self.write("post", "jira/submit", payload, 202)[0]["state"], "failed")
        self.assertFalse(JiraJob.objects.exists())
        self.change_task({"meeting_id": self.meeting["id"], "status": "done"}, 404)
        self.write("post", "milestones", {"project_id": self.project.pk, "meeting_id": self.meeting["id"],
                                          "title": "作废会议不可新增"}, 404)
        self.action("report", {"project_id": self.project.pk, "progress": "已作废"}, 404)
        self.assertFalse(Report.objects.exists())

    def test_live_host_can_only_create_agenda_milestones(self):
        payload = {"project_id": self.project.pk, "title": "会中节点", "assignee": self.owner.username}
        ctx = {"meeting_id": self.meeting["id"]}
        self.action("agenda", {"items": [{"project_id": self.project.pk, "minutes": 10}]})
        self.write("post", "milestones", {**payload, **ctx}, 403)
        self.action("lock")
        self.write("post", "milestones", {**payload, **ctx}, 403)
        self.action("start")
        self.client.force_login(self.owner)
        self.write("post", "milestones", {**payload, **ctx}, 403)
        self.client.force_login(self.host)
        self.write("post", "milestones", payload, 403)
        self.write("post", "milestones", {**payload, **ctx, "project_id": self.outside.pk}, 400)
        created = self.write("post", "milestones", {**payload, **ctx}, 201)
        url = f"milestones/{created['id']}"
        self.write("patch", url, {**ctx, "version": 1, "title": "再改"}, 403)
        self.write("delete", url, {**ctx, "version": 1}, 403)
        self.action("end")
        self.write("post", "milestones", {**payload, **ctx}, 409)
        self.assertEqual(Milestone.objects.get(pk=created["id"]).title, payload["title"])

    def test_member_can_void_and_restore_only_own_draft(self):
        self.client.force_login(self.owner)
        self.action("void", status=403)
        self.client.force_login(self.host)
        self.action("void")
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/api/meetings?voided=1").json(), [])
        self.action("restore", status=403)
        self.client.force_login(self.host)
        self.assertEqual([r["id"] for r in self.client.get("/api/meetings?voided=1").json()],
                         [self.meeting["id"]])
        self.action("restore")
        self.action("lock")
        self.action("void", status=403)

    def test_host_local_transfer_preserves_remote_assignee(self):
        self.action("lock")
        self.action("start")
        for gateway, suffix in ((True, 1), (False, 2)):
            with self.subTest(gateway=gateway):
                remote_user = f"jira-owner-{suffix}" if gateway else self.host.username
                self.task = Todo.objects.create(
                    milestone=self.milestone, title="关联待办", assignee=self.owner,
                    jira_key=f"TEST-{suffix}", jira_assignee_account=remote_user,
                    jira_gateway=gateway, sync_state="synced",
                )
                updated = self.change_task({"meeting_id": self.meeting["id"], "title": "会中修订",
                                            "assignee": self.successor.username})
                self.assertEqual(updated["assignee"], self.successor.username)
                self.task.refresh_from_db()
                self.assertEqual(self.task.jira_assignee_account, remote_user)
                self.assertFalse(JiraJob.objects.filter(todo=self.task).exists())

    def test_empty_or_cleared_period_report_does_not_select_project_in_other_meeting(self):
        self.client.force_login(self.reporter)
        second = self.write("post", "meetings", {
            "kind": "week", "start_date": self.meeting["start_date"], "end_date": self.meeting["end_date"],
            "attendees": [self.reporter.username],
        }, 201)
        path = f"/api/meetings/{second['id']}"

        def in_other_meeting():
            return self.outside.pk in [p["id"] for p in self.client.get(path).json()["projects"]]

        base = {"project_id": self.outside.pk, "progress": "", "risk": "", "submitted": False}
        self.action("report", {**base, "report_version": 0})
        self.assertFalse(Report.objects.filter(project=self.outside).exists())
        self.assertFalse(in_other_meeting())
        # Prior versions persisted an empty Report row on first opening a project.
        legacy = Report.objects.create(project=self.outside, kind="week", start_date=second["start_date"],
                                       end_date=second["end_date"])
        self.assertFalse(in_other_meeting())
        self.action("report", {**base, "report_version": legacy.version, "progress": "同步排期"})
        self.assertTrue(in_other_meeting())
        legacy.refresh_from_db()
        self.action("report", {**base, "report_version": legacy.version, "conclusion": "仅第一场的决定"})
        self.assertFalse(in_other_meeting())
        own_project = next(p for p in self.meeting["projects"] if p["id"] == self.outside.pk)
        self.assertEqual(own_project["report"]["conclusion"], "仅第一场的决定")


class HostJiraBatchTests(TransactionTestCase):
    @with_local_jira
    def test_meeting_ends_between_two_rows(self):
        host = Person.objects.create_user("batch-host")
        owner = Person.objects.create_user("batch-owner")
        project = Project.objects.create(name="会中建单", reporter=owner)
        project.followers.add(owner)
        milestone = Milestone.objects.create(project=project, title="批量")
        todos = [Todo.objects.create(milestone=milestone, title=name, assignee=owner) for name in ("甲", "乙")]
        day = date(2026, 12, 11)
        meeting = Meeting.objects.create(
            title="批量建单中散会", host=host, kind="week", start_date=day, end_date=day, status="live",
            agenda=[{"project_id": project.pk, "minutes": 10}],
        )
        self.client.force_login(host)

        def queue_then_end(*args, **kwargs):
            job = queue_job(*args, **kwargs)
            transaction.on_commit(lambda: Meeting.objects.filter(pk=meeting.pk).update(status="ended"))
            return job

        with patch("ops.jira.queue_job", side_effect=queue_then_end):
            response = self.client.post("/api/jira/submit", {
                "todo_ids": [t.pk for t in todos], "meeting_id": meeting.pk,
            }, content_type="application/json")
        self.assertEqual(response.status_code, 202)
        self.assertEqual([row["state"] for row in response.json()], ["queued", "failed"])
        self.assertEqual(JiraJob.objects.get().todo_id, todos[0].pk)
        self.assertEqual(Audit.objects.filter(action="jira_submit").count(), 1)


class ConcurrentPeriodReportsTests(TransactionTestCase):
    def test_two_meetings_edit_same_report_base_only_one_can_commit(self):
        reporter = Person.objects.create_user("period-owner")
        project = Project.objects.create(name="同周期", reporter=reporter)
        day = date(2026, 12, 4)
        meetings = [
            Meeting.objects.create(
                title=f"会议 {i}", host=reporter, kind="week", start_date=day, end_date=day,
                agenda=[{"project_id": project.pk, "minutes": 5}],
            ) for i in range(2)
        ]
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(reporter)
        for base in (0, 1):
            gate = Barrier(2, timeout=10)
            for meeting in meetings:
                meeting.refresh_from_db()

            def submit(i):
                close_old_connections()
                try:
                    gate.wait()
                    meeting = meetings[i]
                    return clients[i].post(f"/api/meetings/{meeting.pk}/report", {
                        "version": meeting.version, "project_id": project.pk, "report_version": base,
                        "progress": f"本期更新 {base}-{i}", "conclusion": f"本场结论 {base}-{i}",
                    }, content_type="application/json").status_code
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(submit, range(2)))
            self.assertCountEqual(outcomes, [200, 409])
            winner = outcomes.index(200)
            expected_text = f"本期更新 {base}-{winner}"
            report = Report.objects.get(project=project)
            self.assertEqual((report.version, report.progress), (base + 1, expected_text))
            for i in range(2):
                row = clients[i].get(f"/api/meetings/{meetings[i].pk}").json()["projects"][0]["report"]
                self.assertEqual((row["version"], row["progress"]), (base + 1, expected_text))
                if i == winner:
                    self.assertEqual(row["conclusion"], f"本场结论 {base}-{winner}")
                else:
                    self.assertNotEqual(row["conclusion"], f"本场结论 {base}-{i}")
