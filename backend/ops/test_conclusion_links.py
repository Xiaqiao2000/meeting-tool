from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from .conclusion_links import execution_rows
from .http import Problem
from .models import (
    Audit, Conclusion, ConclusionLink, EventRemediation, Incident, Meeting, MeetingDeletion,
    Milestone, Person, Project, ProjectEvent, ProjectGroup, RemediationJira, RemediationTask, Todo,
)
from .read import meeting_detail, review


def live_meeting(host, projects):
    day = timezone.localdate()
    meeting = Meeting.objects.create(
        host=host, title="周会", kind="week", start_date=day, end_date=day, status="live",
        agenda=[{"project_id": p.pk, "minutes": 5} for p in projects],
    )
    for project in projects:
        Conclusion.objects.create(meeting=meeting, project=project, text="安排复核")
    return meeting


def tasks(detail, project):
    return next(p for p in detail["projects"] if p["id"] == project.pk)["report"]["conclusion_tasks"]


class ConclusionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = Person.objects.create(username="host")
        cls.member = Person.objects.create(username="member", first_name="跟进人")
        cls.owner = Person.objects.create(username="owner", role="sre")
        cls.other = Person.objects.create(username="other", role="sre")
        cls.p = Project.objects.create(name="容量", reporter=cls.owner)
        cls.p.followers.add(cls.owner, cls.member)
        cls.ms = Milestone.objects.create(project=cls.p, title="节点")
        cls.day = timezone.localdate()
        cls.todo = Todo.objects.create(milestone=cls.ms, title="验证", assignee=cls.member,
                                      end_date=cls.day - timedelta(days=2))
        cls.group = ProjectGroup.objects.create(kind="events", name="验收事件组")
        cls.a, cls.b = (Project.objects.create(name=n, group=cls.group, reporter=cls.owner)
                        for n in ("网络", "中间件"))
        incident = Incident.objects.create(jira_key="OPS-1", reason="事件")
        cls.ea, cls.eb = (ProjectEvent.objects.create(project=p, incident=incident, title="事件")
                          for p in (cls.a, cls.b))
        cls.case = EventRemediation.objects.create(incident=incident, owner=cls.owner)
        cls.fix = RemediationTask.objects.create(remediation=cls.case, title="演练", plan="short",
                                                 assignee=cls.member, due_date=cls.day + timedelta(days=2))
        cls.m = live_meeting(cls.host, [cls.p, cls.a, cls.b])
        cls.url = f"/api/meetings/{cls.m.pk}"

    def setUp(self):
        self.client.force_login(self.owner)

    def send(self, code=200, op="conclusion-links", **fields):
        data = {"version": 1, "project_id": self.p.pk}
        if op == "conclusion-links":
            data.update(action="link", item_kind="todo")
            if fields.get("action") != "create":
                data["todo_id"] = self.todo.pk
        result = self.client.post(self.url + "/" + op, {**data, **fields}, content_type="application/json")
        self.assertEqual(result.status_code, code, result.content[:220])
        return result.json()

    def test_realtime_execution_does_not_modify_frozen_meeting_or_minutes(self):
        linked = self.send()
        row, = tasks(linked, self.p)
        self.assertEqual((linked["version"], row["overdue"], row["remaining_days"]), (2, True, -2))
        self.assertEqual((row["assignee_name"], row["title"]), ("跟进人", "验证"))
        self.send(409, version=2)
        self.send(409, op="report", version=2, conclusion="  ", progress="不应保存")
        ended = self.send(op="end", version=2)
        self.assertEqual(tasks(ended, self.p), [row])
        self.send(409, version=3, action="unlink")
        self.m.refresh_from_db()
        frozen = deepcopy(self.m.snapshot)
        self.assertNotIn("conclusion_tasks", str(frozen))
        minutes = self.client.get(self.url + "/minutes").json()
        next_meeting = live_meeting(self.host, [self.p])
        self.assertEqual(review(next_meeting)["conclusion_tasks"], [row])
        next_url = f"/api/meetings/{next_meeting.pk}"
        self.assertEqual(self.client.post(next_url + "/end", {"version": 1},
                                          content_type="application/json").status_code, 200)
        Todo.objects.filter(pk=self.todo.pk).update(status="done", title="已复核", assignee=self.owner,
                                                   completed_at=timezone.now(), jira_key="OPS-123")
        Project.objects.filter(pk=self.p.pk).update(name="事后重命名")
        detail = meeting_detail(self.m)
        current, = tasks(detail, self.p)
        self.assertEqual((current["status"], current["remaining_days"], current["overdue"]), ("done", None, False))
        self.assertEqual((current["project_name"], current["assignee"], current["jira_key"]), ("容量", "owner", "OPS-123"))
        self.assertEqual(self.client.get(next_url).json()["review"]["conclusion_tasks"], [current])
        self.assertEqual(self.client.get(self.url + "/minutes").json(), minutes)
        self.assertEqual(frozen, self.m.snapshot)
        self.assertEqual(frozen, Meeting.objects.get(pk=self.m.pk).snapshot)
        Todo.objects.filter(pk=self.todo.pk).update(deleted=True)
        deleted, = tasks(self.client.get(self.url).json(), self.p)
        self.assertEqual((deleted["status"], deleted["assignee"], deleted["jira_key"]), ("deleted", "", None))
        self.send(op="void", version=3)
        self.assertEqual(self.client.get(next_url).json()["review"]["conclusion_tasks"], [])
        self.send(op="restore", version=4)
        MeetingDeletion.objects.create(meeting=self.m)
        self.assertEqual(self.client.get(next_url).json()["review"]["conclusion_tasks"], [])

    def test_shared_incident_plan_changes_and_link_removal(self):
        source = {"item_kind": "short_remediation", "todo_id": self.fix.pk}
        self.send(404, **source, project_id=self.b.pk, event_id=self.ea.pk)
        self.send(404, **source, project_id=self.p.pk)
        self.send(404, project_id=self.a.pk, item_kind="long_remediation", todo_id=self.fix.pk)
        self.send(**source, project_id=self.a.pk)
        detail = self.send(**source, project_id=self.b.pk, version=2)
        a, = tasks(detail, self.a)
        b, = tasks(detail, self.b)
        self.assertEqual((a["event_id"], b["event_id"], a["remaining_days"]), (self.ea.pk, self.eb.pk, 2))
        RemediationTask.objects.filter(pk=self.fix.pk).update(plan="long")
        revised = {**source, "item_kind": "long_remediation"}
        self.send(409, **revised, project_id=self.a.pk, version=3)
        self.assertEqual(tasks(self.client.get(self.url).json(), self.a)[0]["item_kind"], "long_remediation")
        self.send(**revised, project_id=self.a.pk, version=3, action="unlink")
        self.assertEqual(RemediationTask.objects.count(), 1)
        RemediationTask.objects.filter(pk=self.fix.pk).delete()
        row, = tasks(self.client.get(self.url).json(), self.b)
        self.assertEqual((row["status"], row["event_id"]), ("deleted", None))
        self.send(**source, project_id=self.b.pk, version=4, action="unlink")
        self.assertFalse(ConclusionLink.objects.exists())

    def test_valid_agenda_and_user_required_even_for_existing_tasks(self):
        for person in (self.member, self.other):
            self.client.force_login(person)
            self.send(403)
        self.client.force_login(self.host)
        Meeting.objects.filter(pk=self.m.pk).update(status="locked")
        self.send(403)
        Meeting.objects.filter(pk=self.m.pk).update(status="live", agenda=[])
        self.send(400)
        self.client.force_login(self.owner)
        Meeting.objects.filter(pk=self.m.pk).update(status="draft", excluded_ids=[self.p.pk])
        self.send(400)
        Meeting.objects.filter(pk=self.m.pk).update(excluded_ids=[])
        Conclusion.objects.filter(meeting=self.m, project=self.p).update(text="  ")
        self.send(409)
        Conclusion.objects.filter(meeting=self.m, project=self.p).update(text="落实容量")
        self.send()
        self.send(409, action="unlink")
        self.send(version=2, action="unlink")
        self.assertTrue(Todo.objects.filter(pk=self.todo.pk).exists())
        self.send(op="report", version=3, conclusion="")
        self.send(409, version=4)
        self.assertEqual(Audit.objects.filter(action__in=("conclusion_link", "conclusion_unlink")).count(), 2)

    def test_create_checks_underlying_task_roles_and_rejects_cross_project_input(self):
        outside = Project.objects.create(name="其他", reporter=self.owner)
        milestone = Milestone.objects.create(project=outside, title="外部")
        todo = Todo.objects.create(milestone=milestone, title="外部", assignee=self.owner)
        data = {"milestone_id": self.ms.pk, "title": "新增普通", "assignee": self.member.username}
        self.send(404, todo_id=todo.pk)
        self.send(404, action="create", todo={**data, "milestone_id": milestone.pk})
        self.send(400, action="create", todo={**data, "meeting_id": self.m.pk + 1})
        self.send(400, action="create", todo={**data, "assignee": self.other.username})
        self.client.force_login(self.host)
        self.send(400, project_id=outside.pk, action="create", todo={**data, "milestone_id": milestone.pk})
        current = self.send(action="create", todo=data)
        row, = tasks(current, self.p)
        self.assertEqual((row["status"], row["remaining_days"], row["title"]), ("open", None, "新增普通"))
        self.assertEqual(Audit.objects.get(action="create", object_type="Todo").after["meeting_id"], self.m.pk)
        self.send(409, action="create", todo=data)
        Project.objects.filter(pk=self.p.pk).update(reporter=self.member)
        self.client.force_login(self.member)
        self.send(403, action="create", version=2, todo={**data, "assignee": self.owner.username})
        self.send(version=2)
        self.assertEqual(Todo.objects.count(), 3)
        self.assertEqual(ConclusionLink.objects.count(), 2)

    def test_remediation_create_validates_event_plan_and_role(self):
        data = {"action": "create", "project_id": self.a.pk, "item_kind": "long_remediation",
                "event_id": self.ea.pk, "todo": {"title": "整改新建", "assignee": self.member.username}}
        self.client.force_login(self.host)
        self.send(403, **data)
        self.client.force_login(self.owner)
        self.send(404, **{**data, "event_id": self.eb.pk})
        self.send(400, **{**data, "todo": {**data["todo"], "plan": "short"}})
        self.assertEqual(RemediationTask.objects.count(), 1)
        detail = self.send(**data)
        row, = tasks(detail, self.a)
        self.assertEqual((row["title"], row["item_kind"], row["event_id"]), ("整改新建", "long_remediation", self.ea.pk))
        self.assertEqual(tasks(detail, self.b), [])
        fix = RemediationTask.objects.get(pk=row["id"])
        self.assertEqual((fix.remediation_id, fix.plan), (self.case.pk, "long"))
        RemediationJira.objects.create(task=fix, jira_gateway=False, payload={}, jira_key="OPS-451")
        self.assertEqual(execution_rows(self.m)[0]["jira_key"], "OPS-451")
        self.ea.delete()
        deleted, = execution_rows(self.m)
        self.assertEqual((deleted["status"], deleted["jira_key"], deleted["event_id"]), ("deleted", None, None))
        self.assertNotIn("整改新建", str(deleted))

    def test_creation_is_atomic_including_lazy_remediation_and_audits(self):
        event = ProjectEvent.objects.create(project=self.a, title="手工事件", recorder=self.owner)
        task = {"title": "复核", "assignee": self.member.username}
        with patch("ops.conclusion_links.audit", side_effect=Problem("写入失败", 409)):
            self.send(409, action="create", todo={**task, "milestone_id": self.ms.pk})
            self.send(409, action="create", item_kind="short_remediation", project_id=self.a.pk,
                      event_id=event.pk, todo=task)
        self.assertEqual(Todo.objects.count(), 1)
        self.assertEqual(RemediationTask.objects.count(), 1)
        self.assertFalse(EventRemediation.objects.filter(manual_event=event).exists())
        self.assertFalse(ConclusionLink.objects.exists())
        self.assertFalse(Audit.objects.exists())
        self.assertEqual(Meeting.objects.get(pk=self.m.pk).version, 1)
        detail = self.send(action="create", item_kind="short_remediation", project_id=self.a.pk,
                           event_id=event.pk, todo=task)
        self.assertEqual(tasks(detail, self.a)[0]["event_id"], event.pk)

    def test_reads_only_referenced_tasks_in_batches_and_excludes_deleted_meetings(self):
        ordinary = Conclusion.objects.get(meeting=self.m, project=self.p)
        event = Conclusion.objects.get(meeting=self.m, project=self.a)
        for i in range(8):
            todo = Todo.objects.create(milestone=self.ms, title=f"普通{i}", assignee=self.member)
            fix = RemediationTask.objects.create(remediation=self.case, title=f"整改{i}", plan="long", assignee=self.member)
            ConclusionLink.objects.create(conclusion=ordinary, source="todo", task_id=todo.pk)
            ConclusionLink.objects.create(conclusion=event, source="long", task_id=fix.pk)
        with self.assertNumQueries(4):
            rows = execution_rows(self.m)
        self.assertEqual(len(rows), 16)
        self.assertNotIn(self.todo.title, [r["title"] for r in rows])
        MeetingDeletion.objects.create(meeting=self.m)
        self.assertEqual(execution_rows(self.m), [])
        self.send(404)


class ConcurrentConclusionTests(TransactionTestCase):
    def test_duplicate_create_from_two_tabs_commits_one_task_and_relation(self):
        host = Person.objects.create(username="host")
        p = Project.objects.create(name="验证", reporter=host)
        p.followers.add(host)
        ms = Milestone.objects.create(project=p, title="实施")
        meeting = live_meeting(host, [p])
        path = f"/api/meetings/{meeting.pk}/conclusion-links"
        data = {"project_id": p.pk, "version": 1, "action": "create", "item_kind": "todo",
                "todo": {"milestone_id": ms.pk, "title": "并发验证", "assignee": host.username}}
        gate = Barrier(2)

        def create():
            close_old_connections()
            try:
                client = Client()
                client.force_login(host)
                gate.wait(timeout=10)
                return client.post(path, data, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as workers:
            requests = [workers.submit(create) for _ in range(2)]
            self.assertEqual(sorted(request.result(timeout=15) for request in requests), [200, 409])
        self.assertEqual(Todo.objects.count(), 1)
        self.assertEqual(ConclusionLink.objects.get().task_id, Todo.objects.get().pk)
        self.assertEqual(Meeting.objects.get(pk=meeting.pk).version, 2)
