"""Generate opt-in private drafts, never publish, push, or open a Jira issue."""
from datetime import datetime, timedelta
from itertools import islice

from django.db.models import Count, Q
from django.utils import timezone

from .http import local_date_bounds
from .models import Meeting, Person, Project, RemediationTask, WorkHistory, WritingReport
from .quarterly import can_write_summary
from .remediation import case_of, events_query
from .runtime_log import event
from .work_items import ARCHIVED
from .writing import fingerprint, generate_document, policy_snapshot
from .writing_sources import options

PERIOD_KEYS = {"weekly": "week", "monthly": "month", "quarterly": "quarter", "yearly": "year"}
MAX_RETRIES = 2


def start_of_period(key, today):
    if key == "weekly":
        return today - timedelta(days=today.weekday()) if today.weekday() == 4 else None
    if (today + timedelta(days=1)).day != 1:
        return None
    if key == "monthly":
        return today.replace(day=1)
    if key == "quarterly" and today.month % 3 == 0:
        return today.replace(day=1, month=today.month - 2)
    if key == "yearly" and today.month == 12:
        return today.replace(day=1, month=1)
    return None


def recipients(key, today, now, scheduled, since):
    if key in PERIOD_KEYS or key == "daily":
        start = today if key == "daily" else start_of_period(key, today)
        if not start:
            return
        end = today + timedelta(days=2) if key == "weekly" else today
        period = {"start_date": start.isoformat(), "end_date": end.isoformat(),
                  "period": PERIOD_KEYS.get(key, "day")}
        users = Person.objects.filter(is_active=True, role__in=("member", "sre")).order_by("pk")
        for user in users.iterator(chunk_size=100):
            if key == "daily":
                yield user, str(today), {**period, "scene": "workbench", "scope": "personal"}
            else:
                yield user, str(today), {**period, "scene": "summary", "scope": "personal", "layout": "projects"}
        if key != "daily":
            projects = Project.objects.exclude(ARCHIVED).select_related("group", "reporter")
            for project in projects.order_by("pk"):
                author = project.reporter
                if author.is_active and can_write_summary(author, project, involved=True):
                    yield author, f"{today}:p{project.pk}", {
                        **period, "scene": "summary", "scope": "project",
                        "project_id": project.pk, "layout": "projects",
                    }
        return

    # A scheduled run also catches late completions from the previous evening.
    # Never retroactively send data from before this specific schedule was enabled.
    lower = max(since, scheduled - timedelta(days=1))
    if key == "after_remediation":
        facts = WorkHistory.objects.filter(kind="fix", at__lte=now)
        candidates = facts.filter(at__gte=lower, snapshot__done=True).values("record_id")
        changes = facts.filter(record_id__in=candidates).order_by("at", "pk")
        completed = set()
        latest = {}
        for fact in changes.iterator(chunk_size=500):
            if not fact.snapshot.get("done") or fact.snapshot.get("deleted"):
                completed.discard(fact.record_id)
            elif fact.record_id not in completed:
                # Editing an already closed task is not another completion.
                completed.add(fact.record_id)
                if fact.at >= lower and not fact.snapshot.get("baseline"):
                    latest[fact.snapshot.get("source")] = fact.pk
        if not latest:
            return
        incident_ids = [int(k[1:]) for k in latest if k and k.startswith("i")]
        manual_ids = [int(k[1:]) for k in latest if k and k.startswith("e")]
        rows = list(events_query().select_related("project").filter(
            Q(incident_id__in=incident_ids) | Q(pk__in=manual_ids)
        ).order_by("pk"))
        case_ids = {case.pk for row in rows if (case := case_of(row))}
        ready = set(RemediationTask.objects.filter(remediation_id__in=case_ids).values("remediation_id").annotate(
            remaining=Count("pk", filter=Q(done=False))
        ).filter(remaining=0).values_list("remediation_id", flat=True))
        followers = set(Project.followers.through.objects.filter(
            project_id__in={row.project_id for row in rows}
        ).values_list("project_id", "person_id"))
        for row in rows:
            case = case_of(row)
            if not case or case.pk not in ready or not case.owner_id or not case.owner.is_active:
                continue
            if (case.owner.effective_role != "admin" and row.project.reporter_id != case.owner_id
                    and (row.project_id, case.owner_id) not in followers):
                continue
            ready.remove(case.pk)
            source = f"i{row.incident_id}" if row.incident_id else f"e{row.pk}"
            yield case.owner, f"r{case.pk}:{latest[source]}", {
                "scene": "event", "project_id": row.project_id, "event_id": row.pk,
            }
        return

    meetings = Meeting.objects.filter(voided_at=None, host__is_active=True).select_related("host").defer("snapshot")
    if key == "before_meeting":
        _, tomorrow = local_date_bounds(today, today)
        meetings = meetings.filter(status__in=("draft", "locked")).filter(
            Q(scheduled_at__gt=now, scheduled_at__lt=tomorrow)
            | Q(scheduled_at=None, start_date=today)
        )
    else:
        meetings = meetings.filter(status="ended", ended_at__gte=lower, ended_at__lte=now)
    for meeting in meetings:
        yield meeting.host, f"m{meeting.pk}", {
            "scene": "agenda" if key == "before_meeting" else "minutes", "meeting_id": meeting.pk,
        }


def _can_reclaim(report, now):
    if report.status != "building":
        return False
    meta = report.document if isinstance(report.document, dict) else {}
    if int(meta.get("_retries", 0)) >= MAX_RETRIES:
        return False
    retry_after = meta.get("_retry_after")
    if retry_after:
        try:
            due = datetime.fromisoformat(retry_after)
            if timezone.is_naive(due):
                due = timezone.make_aware(due, timezone.get_current_timezone())
            return now >= due
        except ValueError:
            pass
    return report.updated_at < now - timedelta(minutes=5)


def claim(owner, identity, opt, now):
    # Reserve one generation atomically. A crash leaves a lease, never an open
    # SQL transaction while waiting on the model. Reclaim expired leases by CAS.
    report, created = WritingReport.objects.get_or_create(
        owner=owner, request_id=identity, defaults={
            "request_hash": fingerprint(opt), "scene": opt["scene"], "scope": opt["scope"],
            "project_id": opt.get("project_id"), "status": "building",
        },
    )
    if created:
        return report
    if not _can_reclaim(report, now):
        return None
    won = WritingReport.objects.filter(pk=report.pk, version=report.version, status="building").update(
        updated_at=now, version=report.version + 1,
    )
    if won:
        report.version += 1
        return report
    return None


def outstanding(recipients_iter, key, now, stop):
    # Look up only this run's keys in the owner/request unique index. Do not
    # re-read every previous day's reports on every one-minute worker tick.
    while not stop.is_set() and (batch := list(islice(recipients_iter, 100))):
        pending = [(owner, f"auto:{key}:{suffix}", data) for owner, suffix, data in batch]
        rows = WritingReport.objects.filter(
            owner_id__in={user.pk for user, _, _ in pending},
            request_id__in={identity for _, identity, _ in pending},
        )
        blocked = {(row.owner_id, row.request_id) for row in rows if not _can_reclaim(row, now)}
        for user, identity, data in pending:
            if (user.pk, identity) not in blocked and user.effective_role in ("member", "sre", "admin"):
                yield user, identity, data


def _schedule_since(schedule, fallback):
    raw = schedule.get("enabled_since") if isinstance(schedule, dict) else None
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
            return parsed
        except ValueError:
            pass
    return fallback


def run_due(stop, now=None):
    now = timezone.localtime(now or timezone.now())
    policy = policy_snapshot()
    for key, schedule in policy.schedules.items():
        if not schedule["enabled"] or now.strftime("%H:%M") < schedule["time"]:
            continue
        hour, minute = map(int, schedule["time"].split(":"))
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        since = _schedule_since(schedule, policy.updated_at)
        candidates = recipients(key, now.date(), now, at, since)
        for user, identity, data in outstanding(candidates, key, now, stop):
            if stop.is_set():
                return
            if policy_snapshot().version != policy.version:
                return
            opt = options(data)
            report = claim(user, identity, opt, now)
            if not report:
                continue
            try:
                def check():
                    if not Person.objects.filter(pk=user.pk, is_active=True, role=user.role).exists():
                        raise ValueError
                    if policy_snapshot().version != policy.version:
                        raise ValueError

                check()
                document = generate_document(user, data, verify=check)
                check()
                status = "draft" if document["citations"] else "empty"
                WritingReport.objects.filter(pk=report.pk, version=report.version, status="building").update(
                    status=status, document=document if status == "draft" else {}, updated_at=timezone.now(),
                )
            except Exception as exc:
                prev_meta = report.document if isinstance(report.document, dict) else {}
                retries = int(prev_meta.get("_retries", 0)) + 1
                failed = retries >= MAX_RETRIES
                backoff = timedelta(minutes=5 * (2 ** (retries - 1)))
                next_meta = {
                    "_retries": retries,
                    "_last_error": type(exc).__name__,
                    **({} if failed else {"_retry_after": (timezone.now() + backoff).isoformat()}),
                }
                WritingReport.objects.filter(pk=report.pk, version=report.version, status="building").update(
                    status="failed" if failed else "building",
                    document=next_meta,
                    updated_at=timezone.now(),
                )
                event("worker", "writing.generation_failed", "ERROR",
                      error_type=type(exc).__name__, retries=retries, status="failed" if failed else "retrying")
