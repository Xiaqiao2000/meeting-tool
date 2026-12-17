"""Recover attributable changes; never infer an old completion from today's done flag."""

from datetime import UTC, datetime

from django.db import migrations, transaction
from django.utils import timezone


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if timezone.is_aware(parsed) else None


def day(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        return value.astimezone(UTC).isoformat()
    return value.isoformat() if value else None


def backfill_history(apps, schema_editor):
    db = schema_editor.connection.alias

    def rows(name):
        return apps.get_model("ops", name)._base_manager.using(db)

    History = apps.get_model("ops", "WorkHistory")
    history = rows("WorkHistory")
    with transaction.atomic(using=db):
        marker = history.filter(kind__in=["coverage", "pause"]).order_by("-id").first()
        if marker and marker.kind == "coverage":
            return
        after = marker.record_id if marker else 0
        now = timezone.now()
        people = {name: (pk, display or name) for pk, name, display in
                  rows("Person").values_list("pk", "username", "first_name")}
        sources = {pk: f"i{incident}" if incident else f"e{event}" for pk, incident, event in
                   rows("EventRemediation").values_list("pk", "incident_id", "manual_event_id")}
        note_created = dict(rows("ProjectNote").values_list("pk", "created_at"))
        deleted_at = {
            (kind, pk): at for kind, model in (("project", "Project"), ("note", "ProjectNote"))
            for pk, at in rows(model).filter(deleted_at__isnull=False).values_list("pk", "deleted_at")
        }
        pending = []
        last = {}
        if marker:
            for fact in history.filter(kind__in=["todo", "fix", "project", "event", "note", "milestone"]).order_by(
                "at", "pk"
            ).iterator(chunk_size=500):
                last[fact.kind, fact.record_id] = fact

        def add(kind, pk, at, pid, uid, data, *, baseline=False):
            prior = last.get((kind, pk))
            if (prior and prior.snapshot.get("unknown_completion") and prior.snapshot.get("done")
                    and data.get("done") and not prior.snapshot.get("deleted")):
                # Repeated upgrades or a later edit cannot establish a missing transition.
                data["unknown_completion"] = True
            if prior and prior.person_id == uid and prior.project_id == pid:
                if prior.snapshot == data or (baseline and prior.snapshot == {**data, "baseline": True}):
                    return
            if baseline:
                # Import time establishes a known state. It is not a project update or task creation.
                data["baseline"] = True
            entry = History(kind=kind, record_id=pk, at=at, project_id=pid, person_id=uid, snapshot=data)
            last[kind, pk] = entry
            pending.append(entry)
            if len(pending) >= 500:
                history.bulk_create(pending, batch_size=500)
                pending.clear()

        kinds = {"Todo": "todo", "RemediationTask": "fix", "Project": "project",
                 "Milestone": "milestone", "ProjectEvent": "event", "ProjectNote": "note"}
        changes = rows("Audit").filter(
            pk__gt=after, result="success", object_type__in=kinds,
            action__in=["create", "update", "import", "delete", "restore", "jira_done"],
        ).order_by("at", "pk")
        for change in changes.iterator(chunk_size=500):
            if not change.object_id.isdecimal() or len(change.object_id) > 19:
                continue
            pk = int(change.object_id)
            if not 0 < pk < 2**63:
                continue
            kind = kinds[change.object_type]
            prior = last.get((kind, pk))
            fields = change.after if isinstance(change.after, dict) else {}
            if change.action == "jira_done" and fields.get("action") != "delete":
                continue
            if change.action in {"delete", "jira_done"}:
                if prior:
                    # A restored project may have an earlier deletion in its audit history.
                    removed = deleted_at.get((kind, pk))
                    at = removed if removed and prior.at <= removed <= change.at else change.at
                    add(kind, pk, at, prior.project_id, prior.person_id, {**prior.snapshot, "deleted": True})
                continue
            pid = fields.get("project_id")
            if kind == "project" and fields.get("name"):
                data = dict(prior.snapshot) if prior else {}
                data.pop("baseline", None)
                data.update(name=fields["name"], status=fields.get("status"), deleted=False)
                if "archived_at" in fields:
                    data["archived"] = bool(fields["archived_at"])
                if "group_kind" in fields:
                    data.update(kind=fields["group_kind"], start=fields.get("start_date"), end=fields.get("end_date"))
                add(kind, pk, change.at, pk, None, data)
                continue
            if type(pid) is not int:
                continue
            if kind == "event" and fields.get("source") == "manual":
                add("event", pk, change.at, pid, None, {
                    "source": f"e{pk}", "title": fields.get("title", ""),
                    "occurred": day(timestamp(fields.get("occurred_at"))),
                })
                continue
            if kind == "milestone":
                add(kind, pk, change.at, pid, people.get(fields.get("assignee"), (None,))[0], {
                    "title": fields.get("title", ""), "end": fields.get("end_date"), "deleted": False,
                })
                continue
            if kind == "note" and fields.get("author") in people:
                uid, owner = people[fields["author"]]
                # The audit (especially with file uploads) may be written in a later quarter.
                created = day(note_created.get(pk)) or (prior.snapshot.get("created") if prior else None)
                at = timestamp(fields.get("updated_at")) or change.at
                if change.action == "create":
                    at = note_created.get(pk) or change.at
                    created = day(at)
                add(kind, pk, at, pid, uid, {
                    "title": fields.get("title", ""), "owner": owner, "created": created, "deleted": False,
                })
                continue
            if kind not in ("todo", "fix"):
                continue
            if kind == "fix" and "done" not in fields:
                # The original Jira date-completion audit recorded only the changed date.
                if prior and "due_date" in fields:
                    add(kind, pk, change.at, None, prior.person_id, {**prior.snapshot, "due": fields["due_date"]})
                continue
            if fields.get("assignee") not in people or not fields.get("title"):
                continue
            uid, owner = people[fields["assignee"]]
            data = {"title": fields["title"], "owner": fields.get("assignee_name") or owner,
                    "block": fields.get("block_reason", "")}
            at = change.at
            if kind == "todo":
                if fields.get("status") not in ("done", "open", "doing"):
                    continue
                completed = timestamp(fields.get("completed_at"))
                data.update(done=fields["status"] == "done", due=fields.get("end_date"), deleted=False,
                            completed=day(completed), milestone=fields.get("milestone_id"))
                if data["done"] and (not prior or not prior.snapshot["done"]):
                    previous_status = (change.before or {}).get("status")
                    if previous_status == "done" or (previous_status is None and change.action != "create"):
                        # A late edit may be the first surviving audit. Its owner and dates
                        # cannot be attributed to the earlier completion.
                        data["unknown_completion"] = True
                    elif completed and completed <= change.at:
                        at = completed
                    elif previous_status not in ("open", "doing"):
                        data["unknown_completion"] = True
                if change.action == "create" and not (data["done"] and completed and completed <= change.at):
                    at = timestamp(fields.get("created_at")) or at
            else:
                if type(fields.get("done")) is not bool:
                    continue
                case_id = fields.get("remediation_id")
                data.update(done=fields["done"], due=fields.get("due_date"), plan=fields.get("plan"),
                            source=sources.get(case_id, f"c{case_id}"), origin=pid)
                if not prior and change.action != "create":
                    data["creation_unknown"] = True
                if case_id not in sources:
                    # Legacy event cascade deletes left no task deletion time. The entry
                    # project alone cannot establish that this task was open at a cutoff.
                    data["unverified_source"] = True
                if data["done"] and not prior and change.action != "create" and (change.before or {}).get("done") is not False:
                    data["unknown_completion"] = True
                pid = None
            add(kind, pk, at, pid, uid, data)

        # Seed an explicit baseline for future cutoffs. Only a reliable creation record
        # or an unchanged first version can establish an earlier state.
        for project in rows("Project").select_related("group").iterator(chunk_size=500):
            add("project", project.pk, project.deleted_at or now, project.pk, None, {
                "name": project.name, "status": project.status,
                "kind": project.group.kind if project.group_id else "standard",
                "archived": bool(project.archived_at),
                "start": day(project.start_date), "end": day(project.end_date), "deleted": bool(project.deleted_at),
            }, baseline=True)
        for entry in rows("Milestone").iterator(chunk_size=500):
            add("milestone", entry.pk, now, entry.project_id, entry.assignee_id, {
                "title": entry.title, "end": day(entry.end_date), "deleted": entry.deleted,
            }, baseline=True)
        live_events = set()
        for event in rows("ProjectEvent").iterator(chunk_size=500):
            live_events.add(event.pk)
            add("event", event.pk, event.updated_at, event.project_id, None, {
                "source": f"i{event.incident_id}" if event.incident_id else f"e{event.pk}",
                "title": event.title, "occurred": day(event.occurred_at),
            })
        for note in rows("ProjectNote").select_related("author").iterator(chunk_size=500):
            at = note.deleted_at or (note.created_at if note.version == 1 else note.updated_at)
            add("note", note.pk, at, note.project_id, note.author_id, {
                "title": note.title, "owner": note.author.first_name or note.author.username,
                "created": day(note.created_at), "deleted": bool(note.deleted_at),
            })
        for task in rows("Todo").select_related("milestone", "assignee").iterator(chunk_size=500):
            prior = last.get(("todo", task.pk))
            at = now
            data = {"title": task.title, "owner": task.assignee.first_name or task.assignee.username,
                    "done": task.status == "done", "due": day(task.end_date), "deleted": task.deleted,
                    "block": task.block_reason, "completed": day(task.completed_at), "milestone": task.milestone_id}
            if not prior and task.version == 1 and not task.deleted:
                at = task.created_at
                if data["done"] and task.completed_at:
                    at = task.completed_at
            if data["done"] and not (prior and prior.snapshot.get("done")) and not (
                task.version == 1 and task.completed_at
            ):
                data["unknown_completion"] = True
            add("todo", task.pk, at, task.milestone.project_id, task.assignee_id, data, baseline=at == now)
        live_fixes = set()
        for task in rows("RemediationTask").select_related("assignee").iterator(chunk_size=500):
            live_fixes.add(task.pk)
            prior = last.get(("fix", task.pk))
            data = {"title": task.title, "owner": task.assignee.first_name or task.assignee.username,
                    "done": task.done, "due": day(task.due_date), "plan": task.plan, "block": task.block_reason,
                    "source": sources.get(task.remediation_id, f"c{task.remediation_id}")}
            if prior and prior.snapshot.get("source") == data["source"] and not prior.snapshot.get("deleted"):
                # These audit facts have no corresponding task columns. Keep them when
                # reconciling the same source so an unchanged task retains its dated fact.
                for field in ("origin", "creation_unknown", "unverified_source"):
                    if field in prior.snapshot:
                        data[field] = prior.snapshot[field]
            if task.done and not (prior and prior.snapshot.get("done")):
                data["unknown_completion"] = True
            add("fix", task.pk, now, None, task.assignee_id, data, baseline=True)
        # Covers old manual-event cascade deletes, including a rollback to a release without signals.
        for (kind, pk), old in list(last.items()):
            if (kind == "fix" and pk not in live_fixes) or (kind == "event" and pk not in live_events):
                if not old.snapshot.get("deleted"):
                    add(kind, pk, now, old.project_id, old.person_id, {**old.snapshot, "deleted": True})
        history.bulk_create(pending, batch_size=500)
        if last or marker:
            history.create(kind="coverage", record_id=after, at=now, snapshot={})


class Migration(migrations.Migration):
    dependencies = [("ops", "0017_note_knowledge")]
    operations = [migrations.RunPython(backfill_history, migrations.RunPython.noop)]
