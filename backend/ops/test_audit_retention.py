from datetime import date, datetime, timedelta
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import Client, TestCase
from django.utils import timezone

from . import audit_retention as retention
from .analytics import project_activity
from .http import Problem
from .knowledge import revisions
from .management.commands.jira_worker import Command
from .models import (
    Audit, Milestone, Person, Project, ProjectGroup, ProjectNote, QuarterlyEdition, QuarterlySummary,
    Todo, WorkHistory,
)
from .notes import note_audit_data
from .quarterly_data import Period, quarterly_rows
from .summaries import with_update_times

API = "/api/audit/retention"
TODAY = date(2027, 1, 5)


def instant(value):
    return timezone.make_aware(datetime.fromisoformat(value))


class AuditRetentionTests(TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(OPS_AUDIT_RETENTION_DIR=tmp / "retention"))
        self.enterContext(patch("django.utils.timezone.now", return_value=instant("2027-01-05T10:00:00")))
        self.admin = Person.objects.create(username="admin", role="admin")
        self.sre = Person.objects.create(username="sre", role="sre")
        self.client.force_login(self.admin)

    def read(self):
        response = self.client.get(API)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def change(self, days, expected=200, **extra):
        current = self.read()
        keep = retention.describe(days, "next")["keep_from"] if type(days) is int and 1 <= days <= 36500 else ""
        data = {"days": days, "keep_from": keep, "version": current["version"], "confirmed": True, **extra}
        response = self.client.post(API, data, content_type="application/json")
        self.assertEqual(response.status_code, expected)
        return response.json()

    def entry(self, at, *, kind="Todo", pk=1, action="create", **fields):
        row = Audit.objects.create(actor="person", object_type=kind, object_id=str(pk), action=action, **fields)
        Audit.objects.filter(pk=row.pk).update(at=at)
        return row

    def test_default_preserves_data_presets_and_custom(self):
        ancient = self.entry(instant("2002-01-01"))
        self.assertIsNone(self.read()["days"])
        self.assertFalse(retention.file_path().exists())
        self.assertEqual(retention.clean_batch("default"), 0)
        for n in (15, 30, 45, 17, 1, 36500):
            with self.subTest(days=n):
                result = self.change(n)
                self.assertEqual(result["days"], n)
                self.assertEqual(result["keep_from"], (TODAY - timedelta(days=n - 1)).isoformat())
                self.assertEqual(result, self.read())
        self.assertTrue(Audit.objects.filter(pk=ancient.pk).exists())
        self.assertEqual(retention.file_path().stat().st_mode & 0o777, 0o600)
        self.assertEqual(Audit.objects.filter(object_type="AuditRetention").count(), 6)
        self.change(36500)
        self.assertEqual(Audit.objects.filter(object_type="AuditRetention").count(), 6)
        self.change(None)
        self.assertEqual(self.read()["keep_from"], "")
        self.assertEqual(Audit.objects.last().after, {"days": None})

    def test_only_dedicated_admin_can_preview_or_save(self):
        url = API + "?preview_days=30"
        self.assertEqual(Client().get(API).status_code, 401)
        for role in ("sre", "member", "pending", "admin"):
            client = Client()
            client.force_login(Person.objects.create(username="other-" + role, role=role))
            self.assertEqual(client.get(API).status_code, 200 if role == "sre" else 403)
            self.assertEqual(client.get(url).status_code, 403)
            self.assertEqual(client.post(API, {}, content_type="application/json").status_code, 403)
        Person.objects.filter(pk=self.admin.pk).update(role="sre")
        self.change(30, 403)
        self.assertFalse(retention.file_path().exists())

    def test_reject_fractional_negative_unconfirmed_and_stale_changes(self):
        for days in (True, -1, 0, 36501, "", "30", 1.5, [], {}):
            self.change(days, 400)
        for value in ("0", "-2", "21.5", "36501", "1e2", ""):
            self.assertEqual(self.client.get(API, {"preview_days": value}).status_code, 400)
        self.change(15, 400, confirmed=False)
        self.change(15, 409, keep_from="2026-12-23")
        first = self.read()
        saved = self.change(45)
        self.change(15, 409, version=first["version"])
        self.assertEqual(saved, self.read())
        self.assertEqual(Audit.objects.count(), 1)

    def test_midnight_inclusive_across_years_filter_pagination_and_physical_expiry(self):
        edge = instant("2026-12-22")
        before = self.entry(edge - timedelta(microseconds=1))
        exact = self.entry(edge)
        after = self.entry(edge + timedelta(microseconds=1))
        preview = self.client.get(API, {"preview_days": "15"}).json()
        self.assertEqual(preview["preview"], {"keep_from": "2026-12-22", "count": 1})
        self.assertIsNone(self.read()["days"])
        saved = self.change(15)
        self.client.force_login(self.sre)
        for params, ids in (({"actor": "person"}, [after.pk, exact.pk]),
                            ({"before_id": after.pk}, [exact.pk]), ({"end_date": "2026-12-21"}, []),
                            ({"start_date": "2026-01-01", "object_type": "Todo", "limit": 1}, [after.pk])):
            result = self.client.get("/api/audit", params)
            self.assertIn("no-store", result["Cache-Control"])
            self.assertEqual([row["id"] for row in result.json()], ids)
        self.assertEqual(retention.clean_batch(saved["version"]), 1)
        self.assertFalse(Audit.objects.filter(pk=before.pk).exists())
        self.assertTrue(Audit.objects.filter(pk=exact.pk).exists())
        self.assertEqual(retention.clean_batch(saved["version"]), 0)

    def test_stale_worker_cannot_purge_after_extension_or_pause(self):
        row = self.entry(instant("2026-12-02"))
        short = self.change(15)
        long = self.change(45)
        self.assertEqual(retention.clean_batch(short["version"]), 0)
        self.assertEqual(retention.clean_batch(long["version"]), 0)
        short = self.change(15)
        self.change(None)
        self.assertEqual(retention.clean_batch(short["version"]), 0)
        self.assertTrue(Audit.objects.filter(pk=row.pk).exists())

    def test_corrupt_or_unwritable_policy_never_erases_records(self):
        row = self.entry(instant("2026-12-01"))
        saved = self.change(30)
        with patch("ops.site_files.os.replace", side_effect=PermissionError):
            self.change(15, 503)
        self.assertEqual(self.read(), saved)
        self.assertEqual(Audit.objects.filter(action="retention").count(), 1)
        retention.file_path().write_bytes(b"invalid")
        self.assertEqual(self.client.get(API).status_code, 503)
        self.assertEqual(self.client.get("/api/audit").status_code, 503)
        with self.assertRaises(Problem):
            retention.clean_batch(saved["version"])
        self.assertTrue(Audit.objects.filter(pk=row.pk).exists())

    def test_knowledge_revision_history_and_visible_links_survive_batch_boundaries(self):
        with patch("django.utils.timezone.now", return_value=instant("2026-10-02")):
            project = Project.objects.create(name="知识", reporter=self.sre)
            note = ProjectNote.objects.create(project=project, author=self.sre, title="演练", content="初稿")
            first = note_audit_data(note)
            first.update(hidden="不保留的审计字段", event_ids=[951], tags=["交接"])
            self.entry(instant("2026-10-02"), kind="ProjectNote", pk=note.pk, after=first)
            for content in ("第 2 版", "第 3 版"):
                note.content = content
                note.version += 1
                note.save()
                after = note_audit_data(note)
                self.entry(instant("2026-10-04"), kind="ProjectNote", pk=note.pk, action="update",
                           before=first, after=after)
                first = after
        saved = self.change(15)
        result = revisions(note)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[-1]["event_ids"], [])
        with patch.object(retention, "BATCH_SIZE", 1):
            for _ in range(3):
                self.assertEqual(retention.clean_batch(saved["version"]), 1)
                self.assertEqual(revisions(note), result)
        self.assertFalse(Audit.objects.filter(object_type="ProjectNote").exists())
        editions = WorkHistory.objects.filter(kind="note_version")
        self.assertEqual(editions.count(), 2)
        self.assertTrue(all("hidden" not in row.snapshot for row in editions))

    def test_collect_queue_summary_times_and_activity_survive_cleanup(self):
        with patch("django.utils.timezone.now", return_value=instant("2026-06-01")):
            group = ProjectGroup.objects.create(name="事件组", kind="events")
            project = Project.objects.create(group=group, name="采集", reporter=self.sre)
        event = f"/api/projects/{project.pk}/events/initial-status"
        scheduled = []
        for state in ("queued", "success", "failed", "skipped"):
            scheduled.append(self.entry(instant("2026-08-11"), kind="Project", pk=project.pk,
                                        action="initial_collect", result=state, after={"system_id": "X"}))
        for dt, kind, action in (("2026-08-12", "ProjectSummary", "create"), ("2026-08-25", "ProjectSummary", "update"),
                                 ("2026-08-31", "Meeting", "report"), ("2026-09-01", "Meeting", "conclusion"),
                                 ("2026-09-11", "EventRemediation", "update")):
            self.entry(instant(dt), kind=kind, pk=71, action=action, after={"project_id": project.pk})
        summary = with_update_times([{"id": 71}])
        latest = project_activity({project.pk}, [])
        self.assertEqual(latest[0][project.pk], date(2026, 9, 11))
        status = self.client.get(event).json()
        self.assertEqual([status[k] for k in ("total", "pending", "failed", "skipped")], [4, 1, 1, 1])
        policy = self.change(15)
        self.assertEqual(retention.clean_batch(policy["version"]), 8)
        self.assertEqual(self.client.get(event).json(), status)
        self.assertEqual(with_update_times([{"id": 71}]), summary)
        self.assertEqual(project_activity({project.pk}, []), latest)
        self.assertTrue(Audit.objects.filter(pk=scheduled[0].pk, result="queued").exists())
        Audit.objects.filter(pk=scheduled[0].pk).update(result="failed")
        self.assertEqual(retention.clean_batch(policy["version"]), 1)
        self.assertEqual(self.client.get(event).json(), {**status, "pending": 0, "failed": 2})

    def test_business_rollback_if_history_cannot_be_preserved(self):
        initial = self.entry(instant("2026-10-01"), kind="ProjectSummary", after={"project_id": 1})
        policy = self.change(15)
        with patch("django.db.models.query.QuerySet.delete", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                retention.clean_batch(policy["version"])
        self.assertTrue(Audit.objects.filter(pk=initial.pk).exists())
        self.assertFalse(WorkHistory.objects.filter(kind="summary_at").exists())

    def test_quarterly_editions_and_cross_year_figures_are_independent(self):
        with patch("django.utils.timezone.now", return_value=instant("2026-11-02")):
            project = Project.objects.create(name="跨年", reporter=self.sre)
            milestone = Milestone.objects.create(project=project, title="阶段", assignee=self.sre)
            task = Todo.objects.create(milestone=milestone, title="测试", assignee=self.sre)
            self.entry(instant("2026-11-03"), pk=task.pk)
        task.status = "done"
        task.completed_at = instant("2027-01-01T00:00")
        task.save()
        summary = QuarterlySummary.objects.create(project=project, year=2026, quarter=4)
        saved = QuarterlyEdition.objects.create(summary=summary, edition=1, editor=self.sre,
                                                document={"text": "第四季度"}, evidence={"id": task.pk})
        periods = (Period(2026, 4), Period(2027, 1))

        def figures():
            return [(quarterly_rows(period, person_id=self.sre.pk),
                     quarterly_rows(period, project_id=project.pk)) for period in periods]
        previous = figures()
        self.assertIn("测试", str(previous))
        self.assertEqual(retention.clean_batch(self.change(30)["version"]), 1)
        self.assertEqual(previous, figures())
        saved.refresh_from_db()
        self.assertEqual(saved.document, {"text": "第四季度"})
        self.assertEqual(saved.evidence, {"id": task.pk})

    def test_worker_sweeps_in_bounded_batches_and_skips_completed_day(self):
        for _ in range(5):
            self.entry(instant("2026-09-21"))
        self.change(30)
        stop = Mock()
        stop.wait.side_effect = [False, False, False, False, True]
        with patch.object(retention, "BATCH_SIZE", 2), patch.object(
            retention, "clean_batch", wraps=retention.clean_batch
        ) as sweep, patch("ops.management.commands.jira_worker.close_old_connections"), patch(
            "ops.management.commands.jira_worker.event"
        ):
            Command.run_retention(stop)
        self.assertEqual(sweep.call_count, 3)
        self.assertEqual(Audit.objects.count(), 1)
        self.assertEqual(Audit.objects.get().action, "retention")

    def test_worker_verifies_management_policy_without_changing_its_own_secret(self):
        original = secrets.token_hex(32)
        with self.settings(SECRET_KEY=original):
            self.client = Client()
            self.client.force_login(self.admin)
            policy = self.change(15)
        path = retention.file_path().parent / "verification-key"
        self.entry(instant("2026-12-10"))
        with patch.dict(os.environ, OPS_AUDIT_RETENTION_KEY_FILE=str(path)):
            with self.assertRaises(Problem):
                retention.clean_batch(policy["version"])
            path.write_text(secrets.token_hex(32))
            with self.assertRaises(Problem):
                retention.clean_batch(policy["version"])
            self.assertTrue(Audit.objects.filter(actor="person").exists())
            path.write_text(original + "\n")
            self.assertEqual(retention.clean_batch(policy["version"]), 1)
