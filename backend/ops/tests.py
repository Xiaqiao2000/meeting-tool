import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import BytesIO
from threading import Barrier, Event, current_thread, main_thread
from unittest.mock import Mock, patch

from django.db import close_old_connections, connections
from django.test import Client as WebClient
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from docx import Document

from .jira import next_job
from .jira_client import JiraError
from .test_jira_fixture import with_local_jira
from .models import Audit, JiraJob, Milestone, Person, Project, Todo


class WorkflowTests(TestCase):
    def setUp(self):
        self.owner = Person.objects.create_user(
            "owner", password="test-password", role="sre", first_name="主持人"
        )
        self.member = Person.objects.create_user(
            "member", role="member", first_name="跟进人"
        )
        self.visitor = Person.objects.create_user("visitor")
        self.client.force_login(self.owner)
        self.p = self.write(
            "post", "projects", {"name": "割接计划", "followers": ["member"]}
        )
        self.m = self.write(
            "post", "milestones", {"project_id": self.p["id"], "title": "演练"}
        )
        self.t = self.write(
            "post",
            "todos",
            {
                "milestone_id": self.m["id"],
                "title": "验证回退",
                "assignee": "member",
                "end_date": str(timezone.localdate() - timedelta(days=8)),
            },
        )

    def write(self, method, path, data, status=None):
        response = getattr(self.client, method)(
            "/api/" + path, data=json.dumps(data), content_type="application/json"
        )
        self.assertIn(
            response.status_code,
            [status] if status else [200, 201, 202, 204],
            response.content[:400],
        )
        return response.json() if response.content else None

    def get(self, path):
        response = self.client.get("/api/" + path)
        self.assertEqual(response.status_code, 200, response.content[:400])
        return response.json()

    def meeting(self, start, end):
        return self.write(
            "post",
            "meetings",
            {
                "kind": "week",
                "start_date": str(start),
                "end_date": str(end),
                "attendees": ["member"],
            },
        )

    def transition(self, meeting, action):
        return self.write(
            "post",
            f"meetings/{meeting['id']}/{action}",
            {"version": meeting["version"]},
        )

    def test_detail_ids_and_sort_order_are_bounded(self):
        for section in ("groups", "projects", "milestones", "todos", "meetings"):
            for key in (0, 2**63):
                with self.subTest(section=section, key=key):
                    self.assertEqual(self.client.get(f"/api/{section}/{key}").status_code, 404)
        self.write("post", "groups", {"name": "测试组", "order": 2**32}, 400)
        self.write("patch", f"milestones/{self.m['id']}",
                   {"version": self.m["version"], "order": 2**32}, 400)
        self.write("patch", "projects/0", {"name": "不存在的项目", "followers": ["member"]}, 404)
        self.assertEqual(Project.objects.count(), 1)

    def test_reopen_requires_an_active_owner(self):
        task_path = f"todos/{self.t['id']}"
        done = self.write("patch", task_path, {"status": "done", "version": self.t["version"]})
        self.write("patch", "people/member", {"active": False})
        self.write("patch", task_path, {"status": "open", "version": done["version"]}, 400)
        self.assertEqual(self.get(task_path)["status"], "done")
        project = Project.objects.get(pk=self.p["id"])
        project.followers.add(self.visitor)
        reopened = self.write("patch", task_path,
                              {"status": "open", "assignee": self.visitor.username, "version": done["version"]})
        self.assertEqual((reopened["status"], reopened["assignee"]), ("open", self.visitor.username))

    def test_freeze_and_followup(self):
        today = timezone.localdate()
        meet = self.meeting(today - timedelta(days=13), today - timedelta(days=7))
        path = f"meetings/{meet['id']}"
        meet = self.write(
            "post",
            path + "/report",
            {
                "project_id": self.p["id"],
                "progress": "完成评审",
                "conclusion": "补测回退",
                "version": meet["version"],
            },
        )
        locked = self.transition(meet, "lock")
        live = self.transition(locked, "start")
        ended = self.transition(live, "end")
        self.assertEqual(ended["projects"][0]["todos"][0]["overdue"], True)
        timeline = self.get(f"projects/{self.p['id']}/timeline")
        self.assertEqual([entry["id"] for entry in timeline], [meet["id"]])
        self.assertEqual(timeline[0]["project"]["report"], ended["projects"][0]["report"])
        self.assertNotIn("todos", timeline[0]["project"])
        before = self.get(path + "/minutes?edition=execution")
        self.write(
            "post",
            path + "/report",
            {"version": ended["version"], "project_id": self.p["id"]},
            409,
        )
        self.client.force_login(self.member)
        self.write(
            "patch",
            f"todos/{self.t['id']}",
            {"status": "done", "version": self.t["version"], "meeting_id": meet["id"]},
            409,
        )
        self.write(
            "patch",
            f"todos/{self.t['id']}",
            {"status": "done", "version": self.t["version"]},
        )
        self.assertTrue(before["can_revise"])
        self.assertEqual(self.get(path + "/minutes?edition=execution"), {**before, "can_revise": False})
        self.assertEqual(self.get(path), ended)
        self.client.force_login(self.owner)
        current = self.meeting(today - timedelta(days=6), today)
        self.assertEqual(current["review"]["items"][0]["current_status"], "done")
        self.assertEqual(current["stats"]["done"], 1)
        for edition in ["execution", "km"]:
            doc = self.client.get(
                "/api/" + path + "/minutes", {"edition": edition, "format": "docx"}
            )
            self.assertEqual(doc.status_code, 200)
            content = "\n".join(
                p.text for p in Document(BytesIO(doc.content)).paragraphs
            )
            self.assertIn("验证回退", content)
            self.assertIn("补测回退", content)
            self.assertIn("逾期 1", content)
        self.assertEqual(Audit.objects.filter(action__startswith="export_").count(), 0)

    def test_project_list_summary_and_not_started(self):
        rows = self.get("projects")
        row = next(p for p in rows if p["id"] == self.p["id"])
        detail = self.get(f"projects/{row['id']}")
        self.assertEqual(row["stats"], detail["stats"])
        self.assertEqual(row["milestone_titles"], ["演练"])
        self.assertNotIn("todos", row)
        planned = self.write("post", "projects", {
            "name": "筹备项目", "followers": ["member"], "status": "not_started",
        })
        self.assertEqual(planned["status"], "not_started")
        self.assertEqual([p["id"] for p in self.get("projects?status=not_started")], [planned["id"]])
        self.assertEqual(self.write("patch", f"projects/{planned['id']}", {
            "version": planned["version"], "status": "active",
        })["status"], "active")

    def test_bootstrap_catalog_requires_session(self):
        session = self.get("session?catalog=1")
        self.assertEqual(session["people"], self.get("people"))
        self.assertEqual(session["groups"], self.get("groups"))
        self.assertNotIn("projects", session)
        self.assertEqual(self.get("session?catalog=1&view=projects")["projects"], self.get("projects"))
        self.client.logout()
        self.assertEqual(self.get("session?catalog=1&view=projects"), {"user": None, "auth_mode": "local"})

    def test_audit_date_range_includes_whole_local_day(self):
        start = timezone.make_aware(datetime(2026, 6, 1))
        entries = []
        for offset in (-1, 0, 86_400_000_000 - 1, 86_400_000_000):
            entry = Audit.objects.create(actor="bounds", action="login", object_type="Session")
            Audit.objects.filter(pk=entry.pk).update(at=start + timedelta(microseconds=offset))
            entries.append(entry.pk)
        result = self.get("audit?actor=bounds&start_date=2026-06-01&end_date=2026-06-01")
        self.assertEqual([row["id"] for row in result], [entries[2], entries[1]])

    def test_live_agenda_and_period_selection(self):
        today = timezone.localdate()
        meet = self.meeting(today, today)
        draft = self.get(f"meetings/{meet['id']}")
        p2 = self.write(
            "post", "projects", {"name": "仅有汇报", "followers": ["owner"]}
        )
        updated = self.write(
            "post",
            f"meetings/{meet['id']}/report",
            {"version": draft["version"], "project_id": p2["id"], "progress": "交付"},
        )
        self.assertEqual(len(updated["projects"]), 2)
        locked = self.transition(updated, "lock")
        self.write(
            "patch",
            f"projects/{self.p['id']}",
            {"version": self.p["version"], "status": "paused"},
        )
        self.assertEqual(len(self.get(f"meetings/{meet['id']}")["projects"]), 2)
        preview = self.get(
            f"meetings/preview?kind=month&start_date={today}&end_date={today}"
        )
        self.assertEqual(preview["stats"]["total"], 0)
        self.write(
            "post",
            f"meetings/{meet['id']}/agenda",
            {"version": locked["version"], "items": []},
            409,
        )

    def test_version_and_authorization(self):
        path = f"todos/{self.t['id']}"
        self.client.force_login(self.visitor)
        self.write("patch", path, {"status": "done", "version": 1}, 403)
        self.client.force_login(self.owner)
        updated = self.write("patch", path, {"block_reason": "等待确认", "version": 1})
        self.write("patch", path, {"title": "旧数据", "version": 1}, 409)
        self.write(
            "patch", path, {"assignee": "visitor", "version": updated["version"]}, 400
        )
        self.write(
            "patch",
            f"projects/{self.p['id']}",
            {"followers": ["owner"], "version": 1},
            409,
        )
        self.client.force_login(self.visitor)
        self.write("patch", path, {"title": "越权", "version": updated["version"]}, 403)
        self.write("post", "jira/submit", {"todo_ids": [self.t["id"]]})
        self.assertEqual(JiraJob.objects.count(), 0)
        self.assertEqual(self.get(path)["title"], "验证回退")

    def test_directory_import_atomic(self):
        self.write(
            "post",
            "people/import",
            {"people": [{"id": "new", "name": "同事"}, {"id": "new", "name": "重复"}]},
            400,
        )
        self.assertFalse(Person.objects.filter(username="new").exists())
        self.write("patch", "people/member", {"active": False}, 409)

    def test_csrf_session(self):
        from .test_login_encryption import encrypted_body

        c = WebClient(enforce_csrf_checks=True)
        self.assertEqual(c.get("/api/projects").status_code, 401)
        body = encrypted_body(c, "owner", "test-password")
        r = c.post(
            "/api/login",
            body,
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)
        token = c.cookies["csrftoken"].value
        r = c.post(
            "/api/login",
            body,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(token, c.cookies["csrftoken"].value)

    @with_local_jira
    def test_jira_unknown_result_not_duplicated(self):
        body = {"todo_ids": [self.t["id"]]}
        self.write("post", "jira/submit", body)
        self.write("post", "jira/submit", body)
        self.assertEqual(JiraJob.objects.count(), 1)
        jira = Mock()
        jira.config = {}
        jira.find.return_value = None
        jira.create.side_effect = JiraError("模拟建单超时", True)
        self.assertTrue(next_job(lambda: jira))
        self.assertEqual(Todo.objects.get(pk=self.t["id"]).sync_state, "uncertain")
        self.write("post", "jira/retry", body)
        next_job(lambda: jira)
        self.assertEqual(jira.create.call_count, 1)
        jira.find.return_value = "OPS-23"
        jira.read.return_value = {
            "summary": "验证回退",
            "description": "",
            "assignee": {"name": "member"},
            "status": {"name": "Open"},
        }
        self.write("post", "jira/retry", body)
        next_job(lambda: jira)
        self.assertEqual(self.get(f"todos/{self.t['id']}")["jira_key"], "OPS-23")
        self.assertEqual(jira.create.call_count, 1)

    @with_local_jira
    def test_jira_delete_fail_retains_task(self):
        t = Todo.objects.get(pk=self.t["id"])
        t.jira_key = "OPS-2"
        t.sync_state = "synced"
        t.save()
        self.write("delete", f"todos/{t.pk}", {"version": 1}, 202)
        jira = Mock()
        jira.config = {}
        jira.read.return_value = {
            "summary": "验证回退",
            "description": "",
            "assignee": {"name": "member"},
            "status": {"name": "Open"},
        }
        jira.request.side_effect = JiraError("权限拒绝")
        next_job(lambda: jira)
        self.assertEqual(self.get(f"todos/{t.pk}")["sync_state"], "failed")
        self.write("post", "jira/retry", {"todo_ids": [t.pk]})
        jira.request.side_effect = None
        next_job(lambda: jira)
        self.assertTrue(Todo.objects.get(pk=t.pk).deleted)


class ConcurrentEdits(TransactionTestCase):
    def test_assigning_a_todo_rechecks_owner_after_account_is_disabled(self):
        from .http import person

        actor = Person.objects.create_user("planner", role="sre")
        owner = Person.objects.create_user("assignee", role="member")
        project = Project.objects.create(name="排期", reporter=actor)
        project.followers.add(owner)
        milestone = Milestone.objects.create(project=project, title="排期")
        self.client.force_login(actor)
        other = WebClient()
        other.force_login(actor)
        ready, resume = Event(), Event()

        def lookup_owner(username):
            ready.set()
            self.assertTrue(resume.wait(10))
            return person(username)

        def assign():
            try:
                return other.post("/api/todos", {"title": "复核", "milestone_id": milestone.pk,
                                  "assignee": owner.username}, content_type="application/json").status_code
            finally:
                connections.close_all()

        with patch("ops.projects.person", lookup_owner), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(assign)
            try:
                self.assertTrue(ready.wait(10))
                response = self.client.patch("/api/people/assignee", {"active": False}, content_type="application/json")
                self.assertEqual(response.status_code, 200)
            finally:
                resume.set()
            self.assertEqual(future.result(), 400)
        self.assertFalse(Todo.objects.exists())

    def test_milestone_deletion_and_todo_creation_check_current_state(self):
        # Pause after resolving the parent project, before either writer takes its lock.
        from .projects import check_meeting

        actor = Person.objects.create_user("plan-owner", role="sre")
        project = Project.objects.create(name="并发排期", reporter=actor)
        project.followers.add(actor)
        self.client.force_login(actor)
        for delayed in ("create", "delete"):
            milestone = Milestone.objects.create(project=project, title="待安排")
            ready, resume = Event(), Event()
            other = WebClient()
            other.force_login(actor)

            def at_project_lock(data, project_id):
                if current_thread() is not main_thread():
                    ready.set()
                    self.assertTrue(resume.wait(10))
                return check_meeting(data, project_id)

            def write(client, action):
                if action == "create":
                    return client.post("/api/todos", {"milestone_id": milestone.pk, "title": "排期",
                                       "assignee": actor.username}, content_type="application/json").status_code
                return client.delete(f"/api/milestones/{milestone.pk}", {"version": milestone.version},
                                     content_type="application/json").status_code

            def competing_request():
                try:
                    return write(other, delayed)
                finally:
                    connections.close_all()

            with self.subTest(delayed=delayed), patch("ops.projects.check_meeting", at_project_lock):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(competing_request)
                    try:
                        self.assertTrue(ready.wait(10))
                        expected = 204 if delayed == "create" else 201
                        self.assertEqual(write(self.client, "delete" if delayed == "create" else "create"), expected)
                    finally:
                        resume.set()
                    self.assertEqual(future.result(), 409)
                milestone.refresh_from_db()
                self.assertEqual(milestone.deleted, delayed == "create")
                self.assertEqual(milestone.todos.filter(deleted=False).count(), int(delayed == "delete"))

    def test_same_version_only_commits_once(self):
        actor = Person.objects.create_user("editor", role="member")
        p = Project.objects.create(name="协作", reporter=actor)
        p.followers.add(actor)
        ms = Milestone.objects.create(project=p, title="联调")
        t = Todo.objects.create(milestone=ms, assignee=actor, title="原始")
        gate = Barrier(2, timeout=10)

        def submit(title):
            close_old_connections()
            try:
                c = WebClient()
                c.force_login(Person.objects.get(pk=actor.pk))
                gate.wait()
                return c.patch(
                    f"/api/todos/{t.pk}",
                    {"title": title, "version": 1},
                    content_type="application/json",
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(submit, ["修改甲", "修改乙"]))
        self.assertCountEqual(outcomes, [200, 409])
        t.refresh_from_db()
        self.assertEqual(t.version, 2)
