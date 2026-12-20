"""Poll the configured incident source once per system and link matching projects."""

import json
import os
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from http.client import HTTPException
from urllib.request import ProxyHandler, Request, build_opener

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from .events import detail_url, occurrence
from .http import Problem, audit, endpoint, permit, require, text_field
from .jira_client import NoRedirect
from .models import Audit, EventRemediation, Incident, Person, Project, ProjectEvent, WorkHistory
from .projects import project_manager
from .runtime_log import event
from .system_status import record_status


def collection_error(exc):
    if isinstance(exc, DatabaseError):
        return "事件入库失败"
    if isinstance(exc, (ValueError, Problem)):
        return "事件接口返回格式异常"
    return "事件接口连接失败"


def request_incidents(url, system, start, end):
    payload = {
        "systemId": system,
        "startTime": start.strftime("%Y-%m-%d %H:%M:%S"),
        "endTime": end.strftime("%Y-%m-%d %H:%M:%S"),
    }
    req = Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=20) as response:
        max_bytes = 16 * 1024 * 1024
        body = response.read(max_bytes + 1)
    require(len(body) <= max_bytes, "事件查询结果过大")
    rows = json.loads(body)
    require(isinstance(rows, list), "事件接口应返回数组")
    return rows


def source_values(row, time_field):
    require(isinstance(row, dict), "事件记录格式无效")
    key = text_field(row, "jiraKey", required=True, limit=100)
    reason = text_field(row, "eventReason", limit=4000) or key
    values = {
        "reason": reason,
        "affected_service": text_field(row, "AffectedService", limit=32000),
        "handle_process": text_field(row, "handleProcess", limit=32000),
        "level": text_field(row, "level", limit=100),
        "reason_type": text_field(row, "eventReasonType", limit=100),
        "detail_url": detail_url({"detail_url": row.get("url", "")}, ""),
    }
    # A partial response for a shared incident must not erase a known system.
    if row.get("system") is not None:
        label = text_field(row, "system", limit=200)
        if label:
            values["system"] = label
    if time_field in ("time", "occurredAt"):
        raw_time = row.get("time")
        if raw_time in (None, ""):
            raw_time = row.get("occurredAt")
    else:
        raw_time = row.get(time_field)
    stamp = str(raw_time)
    if len(stamp) == 13 and stamp.isascii() and stamp.isdecimal():
        occurred = datetime.fromtimestamp(int(stamp) / 1000, UTC)
    else:
        occurred = occurrence(raw_time)
    if occurred:
        values["occurred_at"] = occurred
    return key, values


@transaction.atomic
def store_incident(system, project_ids, key, fields):
    projects = [
        p
        for p in Project.objects.select_for_update()
        .filter(pk__in=project_ids, group__kind="events")
        .order_by("pk")
        if system in p.event_system_ids
    ]
    if not projects:
        return
    incident, created = Incident.objects.select_for_update().get_or_create(
        jira_key=key, defaults=fields
    )
    systems = sorted(set(incident.system_ids) | {system})
    changes = {
        k: v
        for k, v in {**fields, "system_ids": systems}.items()
        if getattr(incident, k) != v
    }
    if changes:
        for name, value in changes.items():
            setattr(incident, name, value)
        incident.save(update_fields=list(changes))
    added = 0
    for project in projects:
        _, linked = ProjectEvent.objects.get_or_create(
            incident=incident,
            project=project,
            defaults={
                "title": incident.reason[:100],
                "description": incident.reason,
                "detail_url": incident.detail_url,
                "occurred_at": incident.occurred_at,
            },
        )
        added += int(linked)
    if added and not EventRemediation.objects.filter(incident=incident).exists():
        from .incident_report import seed_report_from_event

        first_event = ProjectEvent.objects.filter(incident=incident).select_related(
            "incident", "project__reporter"
        ).order_by("pk").first()
        first_reporter = first_event.project.reporter_id if first_event else None
        seeded = seed_report_from_event(first_event) if first_event else {}
        EventRemediation.objects.create(
            incident=incident, owner_id=first_reporter, version=0, report_stage="draft", report_data=seeded
        )
    if changes and not created:
        update = {
            "title": incident.reason[:100],
            "description": incident.reason,
            "detail_url": incident.detail_url,
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }
        if incident.occurred_at:
            update["occurred_at"] = incident.occurred_at
        ProjectEvent.objects.filter(incident=incident).update(**update)
        if changes.keys() & {"reason", "occurred_at"}:
            from .work_history import capture_event_updates

            capture_event_updates(ProjectEvent.objects.filter(incident=incident))
    return added


def store_rows(records, system, projects, *, new_incident_ids=None):
    counts = {"received": len(records), "added": 0, "existing": 0, "skipped": 0}
    time_field = os.getenv("OPS_INCIDENT_TIME_FIELD", "time")
    for row in records:
        try:
            key, fields = source_values(row, time_field)
        except (Problem, ValidationError):
            counts["skipped"] += 1
            continue
        added = store_incident(system, projects, key, fields)
        if added is None:
            counts["skipped"] += 1
        elif added:
            counts["added"] += added
            if new_incident_ids is not None:
                iid = Incident.objects.filter(jira_key=key).values_list("pk", flat=True).first()
                if iid:
                    new_incident_ids.append(iid)
        else:
            counts["existing"] += 1
    return counts


@endpoint("POST")
def manual_collection(request, data, project_id):
    def check_project(project, actor):
        permit(actor and actor.is_active and project_manager(actor, project))
        require(system in project.event_system_ids, "请先在项目中配置该采集系统")

    system = text_field(data, "system_id", required=True, limit=100)
    projects = Project.objects.filter(pk=project_id, group__kind="events")
    check_project(projects.get(), request.user)
    start = occurrence(data.get("start_time"))
    end = occurrence(data.get("end_time"))
    require(start and end and start < end, "采集开始时间须早于结束时间")
    url = os.environ.get("OPS_INCIDENT_QUERY_URL")
    require(url, "尚未配置生产事件接口 OPS_INCIDENT_QUERY_URL", 503)
    try:
        records = request_incidents(url, system, timezone.localtime(start), timezone.localtime(end))
    except (OSError, HTTPException, ValueError, Problem) as exc:
        record_status("incident_collection", error=collection_error(exc), counts={"failed": 1})
        raise Problem(f"{system} 事件接口请求失败，请检查连接和返回格式后重试", 502) from exc

    new_incident_ids = []
    with transaction.atomic():
        # The upstream request may outlive a role, membership or account change.
        project = projects.select_for_update().get()
        actor = Person.objects.select_for_update().filter(pk=request.user.pk).first()
        check_project(project, actor)
        counts = store_rows(records, system, [project.pk], new_incident_ids=new_incident_ids)
        audit(actor, "collect", project, after={
            "system_id": system, "start_time": start.isoformat(), "end_time": end.isoformat(), **counts
        })
    if new_incident_ids:
        from .incident_report import auto_draft_new_incidents

        auto_draft_new_incidents(new_incident_ids, user=request.user)
    record_status("incident_collection", counts=counts)
    return counts


@endpoint("GET")
@transaction.atomic
def initial_status(request, data, project_id):
    Project.objects.get(pk=project_id, group__kind="events")
    states = list(Audit.objects.filter(
        action="initial_collect", object_type="Project", object_id=str(project_id)
    ).values_list("result", flat=True))
    earlier = WorkHistory.objects.filter(kind="collect_end", record_id=project_id).first()
    counts = earlier.snapshot if earlier else {}
    return {"total": len(states) + counts.get("total", 0), "pending": states.count("queued"),
            "failed": states.count("failed") + counts.get("failed", 0),
            "skipped": states.count("skipped") + counts.get("skipped", 0),
            "configured": bool(os.environ.get("OPS_INCIDENT_QUERY_URL"))}


def collect_initial_periods():
    url = os.environ.get("OPS_INCIDENT_QUERY_URL")
    if not url:
        return
    pending = Audit.objects.filter(action="initial_collect", result="queued")
    for pk in list(pending.order_by("pk").values_list("pk", flat=True)):
        error = ""
        counts = {}
        # Lock just this system's task during the read-only upstream query. If the
        # worker exits, both the event writes and the completion status roll back.
        with transaction.atomic():
            task = pending.select_for_update().filter(pk=pk).first()
            if task is None:
                continue
            payload = task.after
            system = payload["system_id"]
            project_id = int(task.object_id)
            systems = Project.objects.filter(pk=project_id, group__kind="events").values_list("event_system_ids", flat=True).first()
            if system not in (systems or []):
                task.result = "skipped"
            else:
                start = datetime.combine(date.fromisoformat(payload["start_date"]), time.min)
                end = datetime.combine(date.fromisoformat(payload["end_date"]), time(23, 59, 59))
                try:
                    rows = request_incidents(url, system, start, end)
                except (OSError, HTTPException, ValueError, Problem) as exc:
                    task.result = "failed"
                    counts = {"failed": 1}
                    error = collection_error(exc)
                    event("worker", "incident.initial_failed", "WARNING", project_id=project_id,
                          source=system, error_type=type(exc).__name__)
                else:
                    counts = store_rows(rows, system, [project_id])
                    task.after = {**payload, **counts}
                    task.result = "success"
            task.save(update_fields=["after", "result"])
        if task.result != "skipped":
            record_status("incident_collection", error=error, counts=counts)


def collect_incidents():
    url = os.environ.get("OPS_INCIDENT_QUERY_URL")
    if not url:
        return
    systems = {}
    for pk, ids in Project.objects.filter(group__kind="events").values_list(
        "pk", "event_system_ids"
    ):
        for system in ids:
            systems.setdefault(system, []).append(pk)
    end = timezone.localtime()
    totals = Counter()
    error = ""
    for system, projects in systems.items():
        try:
            records = request_incidents(url, system, end - timedelta(hours=24), end)
            new_ids = []
            counts = store_rows(records, system, projects, new_incident_ids=new_ids)
            if new_ids:
                from .incident_report import auto_draft_new_incidents

                auto_draft_new_incidents(new_ids)
            totals.update(counts)
            if counts["skipped"]:
                event(
                    "worker",
                    "incident.invalid_rows",
                    "WARNING",
                    source=system,
                    count=counts["skipped"],
                )
        except (OSError, HTTPException, ValueError, DatabaseError, Problem) as exc:
            totals["failed"] += 1
            error = collection_error(exc)
            event(
                "worker",
                "incident.collect_failed",
                "WARNING",
                error_type=type(exc).__name__,
                source=system,
            )
    if systems:
        record_status("incident_collection", error=error, counts=dict(totals))
