from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase
from django.utils import timezone


class HistoricalEventOwnerTests(TestCase):
    def test_migration_preserves_assigned_owners_activity_and_snapshots_on_rerun(self):
        apps = MigrationExecutor(connection).loader.project_state([("ops", "0011_summary_push")]).apps
        Person = apps.get_model("ops", "Person")
        Group = apps.get_model("ops", "ProjectGroup")
        Project = apps.get_model("ops", "Project")
        Incident = apps.get_model("ops", "Incident")
        Event = apps.get_model("ops", "ProjectEvent")
        Case = apps.get_model("ops", "EventRemediation")
        Task = apps.get_model("ops", "RemediationTask")
        Day = apps.get_model("ops", "RemediationDay")
        Meeting = apps.get_model("ops", "Meeting")

        reporter, later, recorder = (Person.objects.create(username=name) for name in ("historical", "later", "recorder"))
        group = Group.objects.create(name="历史事件组", kind="events")
        # First link order differs from project creation order, incident date order and latest update.
        b = Project.objects.create(name="后收录", reporter_id=later.pk, group_id=group.pk)
        a = Project.objects.create(name="先收录", reporter_id=reporter.pk, group_id=group.pk, archived_at=timezone.now())
        standard = Project.objects.create(name="普通", reporter_id=reporter.pk)
        now = timezone.now()
        today = timezone.localdate()
        introduced = Incident.objects.create(jira_key="TEST-NEW")
        populated = Incident.objects.create(jira_key="TEST-PLAN")
        assigned = Incident.objects.create(jira_key="TEST-ASSIGN")
        orphan = Incident.objects.create(jira_key="TEST-ORPHAN")
        unlinked = Incident.objects.create(jira_key="TEST-UNLINKED-PLAN")
        Case.objects.create(incident_id=unlinked.pk, long_plan="未收录的历史方案", version=3)
        for incident in (introduced, populated, assigned):
            Event.objects.create(project_id=a.pk, incident_id=incident.pk, occurred_at=now, title="先收录")
            Event.objects.create(project_id=b.pk, incident_id=incident.pk, occurred_at=now-timedelta(days=5), title="后收录")
        existing = Case.objects.create(incident_id=populated.pk, short_plan="应急修复", long_plan="长期修复", version=4)
        task = Task.objects.create(remediation_id=existing.pk, plan="short", title="复核", assignee_id=later.pk)
        Day.objects.create(remediation_id=existing.pk, day=today-timedelta(days=10))
        old_assignment = Case.objects.create(incident_id=assigned.pk, owner_id=later.pk, version=3)
        manual = Event.objects.create(project_id=a.pk, recorder_id=recorder.pk, title="手工记录人")
        blank = Event.objects.create(project_id=a.pk, title="无记录人")
        planned = Event.objects.create(project_id=a.pk, recorder_id=recorder.pk, title="已有方案但无主")
        Case.objects.create(manual_event_id=planned.pk, short_plan="原措施", version=2)
        plain = Event.objects.create(project_id=standard.pk, title="普通项目旧数据")
        snapshot = {"cases": [{"id": existing.pk, "owner": "", "short_plan": "当时的方案"}]}
        meeting = Meeting.objects.create(title="往期会议", host_id=later.pk, kind="week", status="ended",
                                         start_date=today, end_date=today, snapshot=snapshot)
        migrate = import_module("ops.migrations.0012_backfill_event_owners").backfill_event_owners
        editor = SimpleNamespace(connection=connection)
        migrate(apps, editor)
        auto = Case.objects.get(incident_id=introduced.pk)
        self.assertEqual((auto.owner_id, auto.version), (reporter.pk, 0))
        existing.refresh_from_db()
        self.assertEqual((existing.owner_id, existing.version, existing.short_plan, existing.long_plan),
                         (reporter.pk, 5, "应急修复", "长期修复"))
        old_assignment.refresh_from_db()
        self.assertEqual((old_assignment.owner_id, old_assignment.version), (later.pk, 3))
        self.assertFalse(Case.objects.filter(incident_id=orphan.pk).exists())
        detached = Case.objects.get(incident_id=unlinked.pk)
        self.assertEqual((detached.owner_id, detached.long_plan, detached.version), (None, "未收录的历史方案", 3))
        private = Case.objects.get(manual_event_id=manual.pk)
        self.assertEqual((private.owner_id, private.version), (recorder.pk, 0))
        self.assertEqual(Case.objects.get(manual_event_id=blank.pk).owner_id, reporter.pk)
        preserved = Case.objects.get(manual_event_id=planned.pk)
        self.assertEqual((preserved.owner_id, preserved.short_plan, preserved.version), (reporter.pk, "原措施", 3))
        self.assertFalse(Case.objects.filter(manual_event_id=plain.pk).exists())

        state = list(Case.objects.order_by("pk").values())
        migrate(apps, editor)
        self.assertEqual(state, list(Case.objects.order_by("pk").values()))
        self.assertEqual(list(Task.objects.values_list("pk", "remediation_id", "assignee_id", "title")),
                         [(task.pk, existing.pk, later.pk, "复核")])
        self.assertEqual(list(Day.objects.values_list("remediation_id", "day")), [(existing.pk, today-timedelta(days=10))])
        meeting.refresh_from_db()
        self.assertEqual(meeting.snapshot, snapshot)
