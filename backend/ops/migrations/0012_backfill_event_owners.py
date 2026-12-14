from django.db import migrations, transaction
from django.db.models import F


def source_rows(rows, key, *fields):
    """Read source keys in bounded batches, including only the first occurrence."""
    last = 0
    while True:
        batch = list(rows.filter(**{f"{key}__gt": last}).order_by(key)
                     .values_list(key, *fields).distinct()[:500])
        if not batch:
            return
        yield from batch
        last = batch[-1][0]


def fill_case(cases, source, initial_owner, reporter):
    case, created = cases.select_for_update().get_or_create(**source, defaults={"owner_id": initial_owner, "version": 0})
    if not created and case.owner_id is None:
        cases.filter(pk=case.pk, owner_id__isnull=True).update(owner_id=reporter, version=F("version") + 1)


def backfill_event_owners(apps, schema_editor):
    db = schema_editor.connection.alias
    events = apps.get_model("ops", "ProjectEvent")._base_manager.using(db)
    projects = apps.get_model("ops", "Project")._base_manager.using(db)
    incidents = apps.get_model("ops", "Incident")._base_manager.using(db)
    cases = apps.get_model("ops", "EventRemediation")._base_manager.using(db)
    group_events = events.filter(project__group__kind="events")

    collected = group_events.filter(incident_id__isnull=False, incident__remediation__owner_id__isnull=True)
    for (incident_id,) in source_rows(collected, "incident_id"):
        with transaction.atomic(using=db):
            if not incidents.select_for_update().filter(pk=incident_id).exists():
                continue
            # Earliest physical link, including a project archived or regrouped since collection.
            reporter = (events.filter(incident_id=incident_id).order_by("pk")
                        .values_list("project__reporter_id", flat=True).first())
            if reporter is not None:
                fill_case(cases, {"incident_id": incident_id}, reporter, reporter)

    manual = group_events.filter(incident_id__isnull=True, private_remediation__owner_id__isnull=True)
    for event_id, project_id in source_rows(manual, "pk", "project_id"):
        with transaction.atomic(using=db):
            # Match project -> event -> case lock order used to maintain manual records.
            reporter = (projects.select_for_update().filter(pk=project_id)
                        .values_list("reporter_id", flat=True).first())
            event = (group_events.select_for_update().filter(pk=event_id, project_id=project_id, incident_id__isnull=True)
                     .values("recorder_id").first())
            if reporter is not None and event:
                # Before this release a manual record without a case displayed its recorder as owner.
                fill_case(cases, {"manual_event_id": event_id}, event["recorder_id"] or reporter, reporter)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("ops", "0011_summary_push")]
    operations = [migrations.RunPython(backfill_event_owners, migrations.RunPython.noop)]
