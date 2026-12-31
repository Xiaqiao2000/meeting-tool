from datetime import datetime

from django.db.models import Count, F, Max, Prefetch, Q
from django.utils import timezone

from .http import require, stamp
from .jira_create_api import gateway_enabled
from .jira_permissions import linked_assignee
from .models import (
    Audit,
    Conclusion,
    CopiedReport,
    Meeting,
    Milestone,
    Person,
    Project,
    Report,
    Todo,
)


def person_json(u, *, include_mobile=False):
    return {
        "id": u.username,
        "name": u.first_name or u.username,
        "role": u.effective_role,
        "active": u.is_active,
        "dept": u.department,
        "email": u.email,
        **({"mobile": u.push_mobile} if include_mobile else {}),
    }


def group_json(g):
    return {"id": g.pk, "name": g.name, "order": g.order, "active": g.active, "kind": g.kind}


def username_prefetch(relation):
    return Prefetch(relation, queryset=Person.objects.only("username"))


def with_event_summary(projects, event_filter=None):
    return projects.annotate(
        event_count=Count("events", filter=event_filter),
        last_event_at=Max("events__updated_at", filter=event_filter),
        last_occurred_at=Max("events__occurred_at", filter=event_filter),
    )


def project_json(p):
    result = {
        "id": p.pk,
        "name": p.name,
        "group_id": p.group_id,
        "group_kind": p.group.kind if p.group_id else "standard",
        "reporter": p.reporter.username,
        "followers": [u.username for u in p.followers.all()],
        "status": p.status,
        "start_date": stamp(p.start_date),
        "end_date": stamp(p.end_date),
        "risk": p.risk,
        "sprint_active": p.sprint_active,
        "sprint_target_date": stamp(p.sprint_target_date),
        "sprint_scope": p.sprint_scope or {},
        "archived_at": stamp(p.archived_at),
        "deleted_at": stamp(p.deleted_at),
        "event_system_ids": p.event_system_ids,
        "version": p.version,
    }
    if result["group_kind"] == "events":
        if hasattr(p, "event_count"):
            count, updated, occurred = p.event_count, p.last_event_at, p.last_occurred_at
        else:  # Single-project create/edit response.
            summary = p.events.aggregate(count=Count("pk"), updated=Max("updated_at"), occurred=Max("occurred_at"))
            count, updated, occurred = summary["count"], summary["updated"], summary["occurred"]
        result.update(event_count=count, last_event_at=stamp(updated), last_occurred_at=stamp(timezone.localtime(occurred)) if occurred else None)
    return result


def project_list_query(queryset=None, *, event_filter=None):
    if queryset is None:
        queryset = Project.objects.all()
    return (
        with_event_summary(queryset.select_related("reporter", "group"), event_filter)
        .prefetch_related(username_prefetch("followers"))
        .order_by(F("group__order").asc(nulls_last=True), F("group_id").asc(nulls_last=True), "pk")
    )


def project_list(qs):
    rows = {p.pk: project_json(p) for p in qs}
    if not rows:
        return []
    for row in rows.values():
        row["milestone_titles"] = []
        row["stats"] = dict(total=0, done=0, open=0, overdue=0, blocked=0)
    for pid, title in Milestone.objects.filter(
        project_id__in=rows, deleted=False
    ).values_list("project_id", "title"):
        rows[pid]["milestone_titles"].append(title)
    unfinished = ~Q(status="done")
    counts = Todo.objects.filter(deleted=False, milestone__project_id__in=rows).values(
        "milestone__project_id"
    ).annotate(
        total=Count("pk"),
        done=Count("pk", filter=Q(status="done")),
        overdue=Count("pk", filter=unfinished & Q(end_date__lt=timezone.localdate())),
        blocked=Count("pk", filter=unfinished & ~Q(block_reason="")),
    )
    for result in counts:
        pid = result.pop("milestone__project_id")
        rows[pid]["stats"] = {**result, "open": result["total"] - result["done"]}
    return list(rows.values())


def milestone_json(m):
    return {
        "id": m.pk,
        "project_id": m.project_id,
        "title": m.title,
        "description": m.description,
        "assignee": m.assignee.username if m.assignee_id else None,
        "order": m.order,
        "start_date": stamp(m.start_date),
        "end_date": stamp(m.end_date),
        "version": m.version,
    }


def todo_json(t):
    from .models import WORK_FIELDS

    return {
        "id": t.pk,
        "milestone_id": t.milestone_id,
        "project_id": t.milestone.project_id,
        "title": t.title,
        "description": t.description,
        **{key: (t.work_notes or {}).get(key, "") for key in WORK_FIELDS},
        "assignee": t.assignee.username,
        "assignee_name": t.assignee.first_name,
        "start_date": stamp(t.start_date),
        "end_date": stamp(t.end_date),
        "created_at": stamp(t.created_at),
        "completed_at": stamp(t.completed_at),
        "status": t.status,
        "priority": t.priority,
        "block_reason": t.block_reason,
        "overdue": bool(
            t.status != "done" and t.end_date and t.end_date < timezone.localdate()
        ),
        "version": t.version,
        "jira_key": t.jira_key,
        "jira_status": t.jira_status,
        "jira_gateway": t.jira_gateway or (t.sync_state == "unlinked" and gateway_enabled()),
        "jira_assignee_name": t.jira_assignee_name,
        "jira_assignee_account": linked_assignee(t),
        "sync_state": t.sync_state,
        "sync_error": t.sync_error,
    }


def todos_query():
    return Todo.objects.filter(deleted=False, milestone__project__deleted_at__isnull=True).annotate(
        sdk_assignee=F("jira_baseline__assignee__name")
    ).select_related("assignee", "milestone").defer(
        "jira_baseline", "assignee__password", "milestone__description"
    )


def projects_query():
    milestones = (
        Milestone.objects.filter(deleted=False)
        .select_related("assignee")
        .order_by("order", "pk")
        .prefetch_related(
            Prefetch(
                "todos", queryset=todos_query().order_by("pk"), to_attr="visible_todos"
            )
        )
    )
    return (
        with_event_summary(Project.objects.select_related("group", "reporter"))
        .prefetch_related(
            username_prefetch("followers"),
            Prefetch("milestones", queryset=milestones, to_attr="ordered_milestones"),
        )
        .order_by(F("group__order").asc(nulls_last=True), "group_id", "pk")
    )


def stats(todos):
    done = sum(t["status"] == "done" for t in todos)
    return {
        "total": len(todos),
        "open": len(todos) - done,
        "done": done,
        "overdue": sum(t["overdue"] for t in todos),
        "blocked": sum(
            bool(t["block_reason"]) and t["status"] != "done" for t in todos
        ),
    }


def project_detail(p, period=None, *, locked_at=None):
    tasks, milestones = [], []
    all_tasks, all_milestones = [], []
    meeting_milestones = [] if period and p.group_id and p.group.kind == "events" else p.ordered_milestones
    for m in meeting_milestones:
        rows = m.visible_todos
        all_rows = [todo_json(t) for t in rows]
        if period:
            all_milestones.append({**milestone_json(m), "stats": stats(all_rows)})
            all_tasks.extend(all_rows)
            rows = [
                t
                for t in rows
                if t.status != "done"
                or (
                    t.completed_at
                    and (
                        (locked_at and t.completed_at >= locked_at)
                        or period.start_date <= timezone.localdate(t.completed_at) <= period.end_date
                    )
                )
            ]
            selected = [todo_json(t) for t in rows]
        else:
            selected = all_rows
        milestones.append({**milestone_json(m), "stats": stats(selected)})
        tasks.extend(selected)
    out = {
        **project_json(p),
        "reporter_name": p.reporter.first_name,
        "milestones": milestones,
        "todos": tasks,
        "stats": stats(tasks),
    }
    if period:
        out["all_milestones"] = all_milestones
        out["all_todos"] = all_tasks
        out["all_stats"] = stats(all_tasks)
    return out


def meeting_json(m):
    return {
        "id": m.pk,
        "title": m.title,
        "kind": m.kind,
        "start_date": stamp(m.start_date),
        "end_date": stamp(m.end_date),
        "scheduled_at": stamp(m.scheduled_at),
        "place": m.place,
        "attendees": [u.username for u in m.attendees.all()] if m.pk else [],
        "host": m.host.username if m.host_id else "",
        "status": m.status,
        "current_project_id": m.current_project_id,
        "voided_at": stamp(m.voided_at),
        "version": m.version,
    }


def agenda_locked_at(m):
    if m.status not in ("locked", "live") or not m.agenda:
        return None
    # 同一场议程一次锁定。补开往期会议时，锁定后完成的任务仍需进入本场纪要。
    if value := m.agenda[0].get("locked_at"):
        return datetime.fromisoformat(value)
    # 升级前已锁定的场次，尽量从原有审计恢复时间，不改历史快照。
    return (
        Audit.objects.filter(object_type="Meeting", object_id=str(m.pk), action__in=("lock", "start"), result="success")
        .order_by("pk").values_list("at", flat=True).first()
    )


def agenda_event_ids(m):
    return {
        row["project_id"]: list(dict.fromkeys(row["event_ids"]))
        for row in m.agenda
        if isinstance(row.get("event_ids"), list) and row["event_ids"]
    }


def meeting_projects(m):
    pinned = {row["project_id"]: row["minutes"] for row in m.agenda}
    pinned_events = agenda_event_ids(m)
    locked_at = agenda_locked_at(m)
    exclusions = set(m.excluded_ids)
    reports = {
        r.project_id: r
        for r in Report.objects.filter(
            kind=m.kind, start_date=m.start_date, end_date=m.end_date
        )
    }
    if m.pk:
        reports.update({r.project_id: r for r in CopiedReport.objects.filter(meeting=m)})
    conclusions = (
        dict(Conclusion.objects.filter(meeting=m).values_list("project_id", "text"))
        if m.pk
        else {}
    )
    rows = {}
    automatic_order = {}
    candidates = Q(pk__in=pinned)
    if m.status == "draft":
        candidates |= Q(status="active")
    from .remediation import meeting_events

    projects = list(projects_query().filter(candidates).exclude(pk__in=exclusions))
    incident_rows = meeting_events(
        [p.pk for p in projects if p.group_id and p.group.kind == "events"],
        m.start_date,
        m.end_date,
        selected_events=pinned_events,
    )
    for p in projects:
        row = project_detail(p, m, locked_at=locked_at)
        if row["group_kind"] == "events":
            row["meeting_events"] = incident_rows.get(p.pk, [])
            live_ev_ids = {ev["id"] for ev in row["meeting_events"]}
            row["selected_event_ids"] = [
                eid for eid in pinned_events.get(p.pk, []) if eid in live_ev_ids
            ]
            row["event_selection_invalid"] = p.pk in pinned_events and not row["selected_event_ids"]
        report = reports.get(p.pk)
        has_report = report and (report.progress or report.risk or report.plans or report.submitted)
        if p.pk not in pinned and not (row["todos"] or row.get("meeting_events") or has_report or conclusions.get(p.pk)):
            continue
        row.update(
            minutes=pinned.get(p.pk, 5),
            report={
                "progress": report.progress if report else "",
                "risk": report.risk if report else "",
                "plans": (report.plans or "") if report else "",
                "submitted": report.submitted if report else False,
                "version": report.version if report else 0,
                "conclusion": conclusions.get(p.pk, ""),
            },
        )
        rows[p.pk] = row
        if p.pk not in pinned:
            automatic_order[p.pk] = (
                p.group_id is None,
                p.group.order if p.group else 0,
                p.group_id or 0,
                -row["stats"]["overdue"],
                p.pk,
            )
    ordered_ids = [i for i in pinned if i in rows] + sorted(
        automatic_order, key=automatic_order.get
    )
    return [rows[i] for i in ordered_ids]


def review(m, *, include_execution=True):
    from .conclusion_links import execution_rows

    prev = (
        Meeting.objects.filter(kind=m.kind, status="ended", voided_at__isnull=True, end_date__lte=m.end_date)
        .filter(snapshot__projects__isnull=False)
        .exclude(pk=m.pk)
        .order_by("-ended_at", "-pk")
        .first()
    )
    if not prev or not isinstance(prev.snapshot["projects"], list):
        return {"meeting_id": None, "items": [], **({"conclusion_tasks": []} if include_execution else {})}
    items = [
        t
        for p in prev.snapshot["projects"]
        if isinstance(p, dict) and isinstance(p.get("todos"), list)
        for t in p["todos"]
        if isinstance(t, dict) and t.get("status") != "done"
    ]
    # Some historic snapshots serialized IDs as strings. Never rewrite the snapshot.
    ids = {str(t.get("id")) for t in items}
    valid_ids = [int(pk) for pk in ids if len(pk) <= 19 and pk.isascii() and pk.isdecimal() and 0 < int(pk) < 2**63]
    current = {
        str(pk): status for pk, status in Todo.objects.filter(
            pk__in=valid_ids, deleted=False, milestone__project__deleted_at__isnull=True
        ).values_list("pk", "status")
    }
    return {
        "meeting_id": prev.pk,
        "items": [{**t, "current_status": current.get(str(t.get("id")), "deleted")} for t in items],
        **({"conclusion_tasks": execution_rows(prev)} if include_execution else {}),
    }


def _with_execution(m, detail):
    from .conclusion_links import execution_rows

    by_project = {}
    for row in execution_rows(m):
        by_project.setdefault(str(row["project_id"]), []).append(row)
    # Copy nested dictionaries before attaching live data to a historical response.
    projects = []
    for project in detail["projects"]:
        if isinstance(project, dict) and isinstance(project.get("report"), dict):
            tasks = by_project.get(str(project.get("id")), [])
            # Keep reports without any links identical to the frozen project timeline.
            if tasks or m.status != "ended" or "conclusion_tasks" in project["report"]:
                project = {**project, "report": {**project["report"], "conclusion_tasks": tasks}}
        projects.append(project)
    if m.status == "ended" and isinstance(detail.get("review"), dict):
        previous = detail["review"]
        pk = str(previous.get("meeting_id"))
        tasks = []
        if len(pk) <= 19 and pk.isascii() and pk.isdecimal() and 0 < int(pk) < 2**63:
            prev = Meeting.objects.filter(pk=int(pk), status="ended", kind=m.kind, voided_at__isnull=True).first()
            if prev:
                tasks = execution_rows(prev)
        detail = {**detail, "review": {**previous, "conclusion_tasks": tasks}}
    return {**detail, "projects": projects}


def meeting_detail(m, *, include_execution=True):
    if m.status == "ended":
        require(isinstance(m.snapshot, dict) and isinstance(m.snapshot.get("projects"), list), "未找到正式会议快照", 409)
        detail = {**m.snapshot, "version": m.version, "voided_at": stamp(m.voided_at)}
    else:
        rows = meeting_projects(m)
        detail = {
            **meeting_json(m),
            "projects": rows,
            "stats": stats([t for p in rows for t in p["todos"]]),
            "review": review(m, include_execution=include_execution),
            "excluded_ids": m.excluded_ids,
        }
    return _with_execution(m, detail) if include_execution else detail
