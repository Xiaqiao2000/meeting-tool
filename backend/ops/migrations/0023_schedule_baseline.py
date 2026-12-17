"""Capture schedules known at upgrade without rewriting older period facts."""
from django.db import migrations, transaction
from django.db.models import Q
from django.utils import timezone


def seed_schedules(apps, schema_editor):
    alias = schema_editor.connection.alias
    History = apps.get_model("ops", "WorkHistory")
    history = History.objects.using(alias)
    todos = apps.get_model("ops", "Todo").objects.using(alias)
    milestones = apps.get_model("ops", "Milestone").objects.using(alias)
    now = timezone.now()

    def stamp(d):
        return d.isoformat() if d else None

    with transaction.atomic(using=alias):
        # A baseline is not user activity. If MySQL committed the data before
        # Django registered this migration, the new snapshots also guard replay.
        # A rollback to r14 stops schedule tracking. Only a later snapshot can
        # cover changes made during that gap, including on existing tasks.
        pause = history.filter(kind="pause").order_by("-pk").values_list("pk", flat=True).first()
        current = history.filter(pk__gt=pause) if pause else history
        known = current.filter(kind="todo", snapshot__state__isnull=False).values("record_id")
        pending = todos.filter(deleted=False).exclude(status="done").filter(
            Q(start_date__isnull=False) | Q(status="doing")
        ).exclude(pk__in=known).select_related("milestone", "assignee")
        history.bulk_create([
            History(kind="todo", record_id=t.pk, at=now, project_id=t.milestone.project_id, person_id=t.assignee_id,
                    snapshot={
                        "baseline": True, "created": stamp(t.created_at), "state": t.status, "done": False,
                        "start": stamp(t.start_date), "due": stamp(t.end_date), "milestone": t.milestone_id,
                        "title": t.title, "block": t.block_reason, "owner": t.assignee.first_name or t.assignee.username,
                        "work": t.work_notes or {},
                    }) for t in pending.iterator(chunk_size=500)
        ], batch_size=500)
        known = current.filter(kind="milestone", snapshot__start__isnull=False).values("record_id")
        planned = milestones.filter(deleted=False, start_date__isnull=False).exclude(pk__in=known)
        history.bulk_create([
            History(kind="milestone", record_id=m.pk, at=now, project_id=m.project_id, person_id=m.assignee_id,
                    snapshot={"baseline": True, "title": m.title, "start": stamp(m.start_date), "end": stamp(m.end_date)})
            for m in planned.iterator(chunk_size=500)
        ], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("ops", "0022_writing_documents")]
    operations = [migrations.RunPython(seed_schedules, migrations.RunPython.noop)]
