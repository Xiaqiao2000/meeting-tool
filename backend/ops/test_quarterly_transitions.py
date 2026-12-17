"""Quarter cutoffs across project restoration and periods running older code."""
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase
from django.utils import timezone

from .models import (
    Audit, EventRemediation, Incident, Milestone, Person, Project, ProjectEvent,
    ProjectGroup, ProjectNote, RemediationTask, Todo, WorkHistory,
)
from .read import todo_json
from .work_history import capture_event_updates


def at(stamp):
    return patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime.fromisoformat(stamp)))


class QuarterTransitionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = Person.objects.create(username="before", role="sre")
        cls.next_owner = Person.objects.create(username="after")

    def setUp(self):
        self.client.force_login(self.owner)
        # Historical ORM classes do not trigger today's work-history signals.
        self.legacy = MigrationExecutor(connection).loader.project_state([("ops", "0017_note_knowledge")]).apps

    def old(self, model):
        return self.legacy.get_model("ops", model)._base_manager

    def upgrade(self, stamp):
        migrate = import_module("ops.migrations.0018_backfill_work_history").backfill_history
        editor = SimpleNamespace(connection=connection)
        with at(stamp):
            migrate(self.legacy, editor)
            count = WorkHistory.objects.count()
            migrate(self.legacy, editor)
            self.assertEqual(WorkHistory.objects.count(), count)

    def metrics(self, period="2025/4", project=None):
        scope = "project" if project else "personal"
        response = self.client.get(f"/api/quarterly/{scope}/{period}", {"project_id": project.pk} if project else {})
        self.assertEqual(response.status_code, 200, response.content[:180])
        return {item["key"]: item["value"] for item in response.json()["metrics"]}

    def audit(self, obj, action="create", *, before=None, after=None):
        return Audit.objects.create(actor=self.owner.username, action=action, object_type=type(obj).__name__,
                                    object_id=str(obj.pk), before=before, after=after)

    def evidence(self, period, project=None):
        scope = "project" if project else "personal"
        response = self.client.get(f"/api/quarterly/{scope}/{period}/evidence",
                                   {"project_id": project.pk} if project else {})
        self.assertEqual(response.status_code, 200)
        return response.json()["items"]

    def test_creation_and_save_signal_on_opposite_sides_of_midnight(self):
        with at("2025-12-01"):
            project = Project.objects.create(name="跨年项目", reporter=self.owner)
            stage = Milestone.objects.create(project=project, title="节点")
        last = timezone.make_aware(datetime(2025, 12, 31, 23, 59, 59, 999999))
        first = timezone.make_aware(datetime(2026, 1, 1))
        with patch("django.utils.timezone.now", side_effect=[last, first]):
            pending = Todo.objects.create(milestone=stage, assignee=self.owner, title="待办")
        with patch("django.utils.timezone.now", side_effect=[last, first, first]):
            note = ProjectNote.objects.create(project=project, author=self.owner, title="经验", content="内容")
        self.assertEqual((pending.created_at, note.created_at), (last, last))
        for target in (None, project):
            rows = self.evidence("2025/4", target)
            self.assertCountEqual([(row["title"], row["day"]) for row in rows],
                                  [("待办", "2025-12-31"), ("经验", "2025-12-31")])
            self.assertEqual([row["title"] for row in self.evidence("2026/1", target)], ["待办"])

    def test_edit_and_bulk_collection_timestamps_at_quarter_end(self):
        with at("2025-11-15"):
            group = ProjectGroup.objects.create(kind="events", name="年终事件组")
            project = Project.objects.create(group=group, reporter=self.owner, name="年终事件项目")
            note = ProjectNote.objects.create(project=project, author=self.owner, title="原经验", content="内容")
            incident = Incident.objects.create(jira_key="INC-END", reason="原事件")
            event = ProjectEvent.objects.create(project=project, incident=incident, title="原事件")
            case = EventRemediation.objects.create(incident=incident, owner=self.owner)
            RemediationTask.objects.create(remediation=case, title="跟进", plan="short", assignee=self.owner)
        last = timezone.make_aware(datetime(2025, 12, 31, 23, 59, 59, 999999))
        first = timezone.make_aware(datetime(2026, 1, 1))
        with patch("django.utils.timezone.now", side_effect=[last, first]):
            note.title = "年终经验"
            note.save()
        with at("2026-01-01"):
            events = ProjectEvent.objects.filter(pk=event.pk)
            events.update(title="年终事件", updated_at=last)
            capture_event_updates(events)
        rows = self.evidence("2025/4", project)
        self.assertCountEqual([(row["title"], row["incident"]) for row in rows],
                              [("年终经验", ""), ("跟进", "年终事件")])

    def test_old_note_create_audit_after_new_year_does_not_count_twice(self):
        with at("2025-12-31T23:59:59.999999"):
            project = self.old("Project").create(name="原项目", reporter_id=self.owner.pk)
            note = self.old("ProjectNote").create(project_id=project.pk, author_id=self.owner.pk,
                                                  title="年末经验", content="内容")
        with at("2026-01-01"):
            self.audit(note, after={"project_id": project.pk, "title": note.title,
                                    "author": self.owner.username, "updated_at": note.updated_at.isoformat()})
        self.upgrade("2026-04-01")
        for target in (None, project):
            self.assertEqual([row["day"] for row in self.evidence("2025/4", target)], ["2025-12-31"])
            self.assertEqual(self.evidence("2026/1", target), [])

    def test_year_end_soft_deletion_precedes_save_signal_and_legacy_audit(self):
        with at("2025-12-15"):
            active = Project.objects.create(name="保留项目", reporter=self.owner)
            removed = Project.objects.create(name="删除项目", reporter=self.owner)
            stage = Milestone.objects.create(project=removed, title="节点")
            Todo.objects.create(milestone=stage, assignee=self.owner, title="随项目删除")
            note = ProjectNote.objects.create(project=active, author=self.owner, title="删除经验", content="内容")
            old_project = self.old("Project").create(name="删除旧项目", reporter_id=self.owner.pk)
            self.audit(old_project, after={"name": old_project.name, "group_kind": "standard", "status": "active"})
            old_stage = self.old("Milestone").create(project_id=old_project.pk, title="旧节点")
            self.old("Todo").create(milestone_id=old_stage.pk, assignee_id=self.owner.pk, title="随旧项目删除")
            old_note = self.old("ProjectNote").create(project_id=active.pk, author_id=self.owner.pk,
                                                       title="删除旧经验", content="内容")
            self.audit(old_note, after={"project_id": active.pk, "author": self.owner.username, "title": old_note.title})
        with at("2025-12-31T23:59:59.999999"):
            for obj in (removed, note, old_project, old_note):
                obj.deleted_at = timezone.now()
        with at("2026-01-01"):
            for obj in (removed, note, old_project, old_note):
                obj.save()
            self.audit(old_project, "delete")
            self.audit(old_note, "delete")
        self.assertEqual(self.evidence("2025/4"), [])
        self.upgrade("2026-04-01")
        self.assertEqual(self.evidence("2025/4"), [])

    def test_fix_baselines_keep_provenance_and_reconcile_real_changes(self):
        with at("2025-11-15"):
            group = self.old("ProjectGroup").create(kind="events", name="旧事件组")
            project = self.old("Project").create(group_id=group.pk, name="旧事件项目", reporter_id=self.owner.pk)
            event = self.old("ProjectEvent").create(project_id=project.pk, title="旧事件")
            case = self.old("EventRemediation").create(manual_event_id=event.pk, owner_id=self.owner.pk)
            fix = self.old("RemediationTask").create(remediation_id=case.pk, title="整改", plan="short",
                                                     assignee_id=self.owner.pk)
            audit = self.audit(fix, after={"project_id": project.pk, "remediation_id": case.pk,
                                           "title": fix.title, "assignee": self.owner.username,
                                           "done": False, "plan": "short"})
        self.upgrade("2026-01-15")
        facts = WorkHistory.objects.filter(kind="fix", record_id=fix.pk).order_by("pk")
        self.assertEqual(facts.count(), 1)
        row = self.evidence("2026/1")[0]
        self.assertEqual((row["day"], row["time_unverified"]), ("2025-11-15", False))
        with at("2026-03-01"):
            WorkHistory.objects.create(kind="pause", record_id=audit.pk, at=timezone.now(), snapshot={})
            self.old("RemediationTask").filter(pk=fix.pk).update(done=True, title="回退期间改动")
        self.upgrade("2026-04-01")
        self.assertEqual(facts.count(), 2)
        snapshot = facts.last().snapshot
        self.assertEqual((snapshot["title"], snapshot["origin"]), ("回退期间改动", project.pk))
        self.assertTrue(snapshot["unknown_completion"])
        self.assertEqual(self.metrics("2026/2")["fixes"], 0)

    def test_shared_completion_while_one_project_was_deleted(self):
        self.client.force_login(Person.objects.create(username="admin", role="admin"))
        with at("2025-10-01"):
            group = ProjectGroup.objects.create(kind="events", name="共享整改组")
            removed = Project.objects.create(group=group, reporter=self.owner, name="暂时删除项目")
            active = Project.objects.create(group=group, reporter=self.owner, name="可用项目")
            incident = Incident.objects.create(jira_key="INC-123", reason="故障")
            ProjectEvent.objects.create(project=removed, incident=incident, title="事件甲")
            event = ProjectEvent.objects.create(project=active, incident=incident, title="事件乙")
            case = EventRemediation.objects.create(incident=incident, owner=self.owner)
            fix = RemediationTask.objects.create(remediation=case, title="整改", plan="short", assignee=self.owner)
        url = f"/api/projects/{removed.pk}"
        with at("2025-10-15"):
            self.assertEqual(self.client.delete(url, {"version": 1}, content_type="application/json").status_code, 204)
        with at("2025-11-02"):
            path = f"/api/projects/{active.pk}/events/{event.pk}/remediation/tasks/{fix.pk}"
            result = self.client.patch(path, {"version": 1, "done": True}, content_type="application/json")
            self.assertEqual(result.status_code, 200, result.content[:180])
        with at("2025-12-02"):
            result = self.client.post(url + "/restore", {"version": 2}, content_type="application/json")
            self.assertEqual(result.status_code, 200, result.content[:180])
        self.assertEqual(self.metrics(project=active)["fixes"], 1)
        self.assertEqual(self.metrics(project=removed)["fixes"], 0)

    def test_first_surviving_audit_after_completion_cannot_reassign_credit(self):
        with at("2025-10-01"):
            project = self.old("Project").create(name="普通项目", reporter_id=self.owner.pk)
            stage = self.old("Milestone").create(title="节点", project_id=project.pk)
            task = self.old("Todo").create(title="当时名称", milestone_id=stage.pk, assignee_id=self.owner.pk,
                                           status="open", end_date="2025-10-31")
        with at("2025-11-01"):
            self.old("Todo").filter(pk=task.pk).update(status="done", version=2, completed_at=timezone.now())
        with at("2026-01-03"):
            self.old_update(task, title="已改名", assignee_id=self.next_owner.pk, end_date="2026-02-02")
        self.upgrade("2026-01-20")
        self.client.force_login(self.next_owner)
        self.assertEqual(self.metrics()["todos"], 0)

    def test_old_manual_event_cascade_does_not_invent_open_work(self):
        with at("2025-08-31"):
            group = self.old("ProjectGroup").create(kind="events", name="事件巡检")
            project = self.old("Project").create(name="历史项目", group_id=group.pk, reporter_id=self.owner.pk)
            self.audit(project, after={"name": project.name, "group_kind": "events", "status": "active"})
            event = self.old("ProjectEvent").create(project_id=project.pk, title="登记事件")
            source = {"project_id": project.pk, "source": "manual", "title": event.title}
            self.audit(event, after=source)
            case = self.old("EventRemediation").create(manual_event_id=event.pk, owner_id=self.owner.pk)
            fix = self.old("RemediationTask").create(title="历史级联", remediation_id=case.pk,
                                                     plan="short", assignee_id=self.owner.pk)
            self.audit(fix, after={"project_id": project.pk, "remediation_id": case.pk, "assignee": self.owner.username,
                                   "title": fix.title, "done": False, "plan": "short"})
        with at("2025-11-01"):
            self.audit(event, "delete", before=source)
            case.delete()
            event.delete()
        self.upgrade("2026-01-20")
        self.assertEqual(self.metrics()["open"], 0)

    def old_update(self, task, **fields):
        current = Todo.objects.get(pk=task.pk)
        before = todo_json(current)
        if "status" in fields:
            fields["completed_at"] = timezone.now() if fields["status"] == "done" else None
        self.old("Todo").filter(pk=task.pk).update(**fields, version=current.version + 1)
        current.refresh_from_db()
        return self.audit(current, "update", before=before, after=todo_json(current))

    def test_two_rollbacks_replay_only_new_transfers_and_reopens(self):
        with at("2025-12-31T20:00:00"):
            project = Project.objects.create(name="重升检查", reporter=self.owner)
            stage = Milestone.objects.create(project=project, title="节点")
            task = Todo.objects.create(milestone=stage, assignee=self.owner, title="第四季交付", status="doing")
            audit = self.audit(task, after=todo_json(task))
        with at("2025-12-31T23:59:59.999995"):
            task.status, task.completed_at = "done", timezone.now()
            task.version += 1
            task.save()
            WorkHistory.objects.create(kind="pause", record_id=audit.pk, at=timezone.now(), snapshot={})
        with at("2026-01-01T00:00:00"):
            self.old_update(task, status="open", assignee_id=self.next_owner.pk, title="转派乙")
        with at("2026-03-31T23:59:59.999999"):
            self.old_update(task, status="done", title="第一季乙交付")
        with at("2026-04-01T00:00:00"):
            audit = self.old_update(task, assignee_id=self.owner.pk, title="完成后转甲")
        self.upgrade("2026-04-15")
        with at("2026-06-01"):
            WorkHistory.objects.create(kind="pause", record_id=audit.pk, at=timezone.now(), snapshot={})
        with at("2026-06-29"):
            self.old_update(task, status="open", title="第二季重开")
        with at("2026-07-01T00:00:00"):
            self.old_update(task, status="done", title="第三季交付")
        self.upgrade("2026-07-02")
        for actor, expected in (
            (self.owner, [(1, 0), (0, 0), (0, 1), (1, 0)]),
            (self.next_owner, [(0, 0), (1, 0), (0, 0), (0, 0)]),
        ):
            self.client.force_login(actor)
            for index, period in enumerate(("2025/4", "2026/1", "2026/2", "2026/3")):
                with self.subTest(owner=actor.username, period=period):
                    metrics = self.metrics(period)
                    self.assertEqual((metrics["todos"], metrics["open"]), expected[index])
        q1 = self.client.get("/api/quarterly/personal/2026/1/evidence").json()["items"]
        self.assertEqual([(row["title"], row["day"]) for row in q1], [("第一季乙交付", "2026-03-31")])

    def test_event_cascade_during_rollback_preserves_previous_quarter(self):
        with at("2025-08-15"):
            group = ProjectGroup.objects.create(kind="events", name="回退事件组")
            project = Project.objects.create(group=group, reporter=self.owner, name="手工项目")
            event = ProjectEvent.objects.create(project=project, title="手工事件")
            case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
            RemediationTask.objects.create(remediation=case, title="整改", plan="long", assignee=self.owner)
            WorkHistory.objects.create(kind="pause", record_id=0, at=timezone.now(), snapshot={})
        with at("2026-01-02"):
            self.audit(event, "delete", before={"project_id": project.pk, "source": "manual", "title": event.title})
            self.old("EventRemediation").filter(pk=case.pk).delete()
            self.old("ProjectEvent").filter(pk=event.pk).delete()
        self.upgrade("2026-04-15")
        self.assertEqual(self.metrics()["open"], 1)
        self.assertEqual(self.metrics("2026/1")["open"], 0)
