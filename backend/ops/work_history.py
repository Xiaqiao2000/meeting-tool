"""Record quarter-relevant facts inside the transaction that changes the source."""

from datetime import UTC, datetime

from django.db.models.signals import post_save, pre_delete
from django.utils import timezone

from .models import Milestone, Project, ProjectEvent, ProjectNote, RemediationTask, Todo, WorkHistory


def date_text(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        return value.astimezone(UTC).isoformat()
    return str(value) if value else None


def event_key(incident_id, event_id):
    return f"i{incident_id}" if incident_id else f"e{event_id}"


def project_state(project):
    return project.pk, None, {
        "name": project.name,
        "kind": project.group.kind if project.group_id else "standard",
        "status": project.status,
        "archived": bool(project.archived_at),
        "deleted": bool(project.deleted_at),
        "start": date_text(project.start_date),
        "end": date_text(project.end_date),
    }


def event_state(event):
    return event.project_id, None, {
        "source": event_key(event.incident_id, event.pk),
        "title": event.title,
        "occurred": date_text(event.occurred_at),
    }


def milestone_state(row):
    return row.project_id, row.assignee_id, {
        "title": row.title, "start": date_text(row.start_date), "end": date_text(row.end_date), "deleted": row.deleted,
    }


def note_state(note):
    return note.project_id, note.author_id, {
        "title": note.title, "created": date_text(note.created_at), "deleted": bool(note.deleted_at),
        "owner": note.author.first_name or note.author.username,
    }


def task_state(row):
    data = {
        "title": row.title,
        "owner": row.assignee.first_name or row.assignee.username,
        "block": row.block_reason,
    }
    if isinstance(row, Todo):
        data.update(done=row.status == "done", deleted=row.deleted, due=date_text(row.end_date),
                    milestone=row.milestone_id, completed=date_text(row.completed_at), start=date_text(row.start_date),
                    created=date_text(row.created_at), state=row.status, work=row.work_notes or {})
        return row.milestone.project_id, row.assignee_id, data
    case = row.remediation
    data.update(done=row.done, due=date_text(row.due_date), plan=row.plan,
                source=event_key(case.incident_id, case.manual_event_id))
    return None, row.assignee_id, data


SOURCES = {
    Project: ("project", project_state),
    ProjectEvent: ("event", event_state),
    Milestone: ("milestone", milestone_state),
    ProjectNote: ("note", note_state),
    Todo: ("todo", task_state),
    RemediationTask: ("fix", task_state),
}


def capture(sender, instance, using, *, raw=False, update_fields=None, removing=False, created=False, **kwargs):
    if raw:
        return
    if sender is Todo and update_fields and update_fields.isdisjoint(
        {"milestone", "milestone_id", "title", "status", "end_date", "assignee", "assignee_id",
         "block_reason", "deleted", "completed_at", "start_date", "work_notes"}
    ):
        return
    kind, serialize = SOURCES[sender]
    project_id, person_id, snapshot = serialize(instance)
    if removing:
        snapshot["deleted"] = True
    # The database write and post_save may fall on opposite sides of midnight.
    if not removing and sender in (Project, ProjectNote) and instance.deleted_at:
        when = instance.deleted_at
    elif created and sender in (Todo, ProjectNote):
        when = instance.created_at
    elif not removing and sender in (ProjectNote, ProjectEvent) and (not update_fields or "updated_at" in update_fields):
        when = instance.updated_at
    else:
        when = timezone.now()
    if sender is Todo and instance.status == "done" and instance.completed_at and not instance.deleted:
        # Crossing midnight while saving must not move the completion into the next quarter.
        previous = WorkHistory.objects.using(using).filter(kind=kind, record_id=instance.pk).order_by("-pk").first()
        if not previous or not previous.snapshot.get("done"):
            when = instance.completed_at
    WorkHistory.objects.using(using).create(
        kind=kind, record_id=instance.pk, at=when, project_id=project_id, person_id=person_id,
        snapshot=snapshot,
    )


def mark_deleted(sender, instance, using, **kwargs):
    capture(sender, instance, using, removing=True)


def capture_event_updates(events):
    """The incident collector updates every linked event in one SQL statement."""
    WorkHistory.objects.bulk_create([
        WorkHistory(kind="event", record_id=row.pk, project_id=row.project_id,
                    at=row.updated_at, snapshot=event_state(row)[2])
        for row in events.only("project_id", "incident_id", "title", "occurred_at", "updated_at")
    ], batch_size=500)


def register():
    for source in SOURCES:
        post_save.connect(capture, sender=source, dispatch_uid="ops.work_history.save")
        pre_delete.connect(mark_deleted, sender=source, dispatch_uid="ops.work_history.delete")
