from django.db import transaction
from django.db.models import Max

from .http import (
    audit,
    date_field,
    dates,
    endpoint,
    integer,
    permit,
    require,
    save_change,
    text_field,
    version,
)
from .models import Audit, CopiedReport, Project, ProjectEvent, ProjectSummary, WorkHistory
from .projects import project_manager
from .quarterly_data import WorkPeriod, quarterly_rows, work_counts


def can_write_summary(user, project, *, involved=False):
    if project.reporter_id == user.pk and project.group_id and project.group.kind == "events":
        return True
    return (involved and user.effective_role == "sre") or project_manager(user, project)


def summary_json(row):
    return {
        "id": row.pk,
        "project_id": row.project_id,
        "project_name": row.project.name,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "progress": row.progress,
        "risk": row.risk,
        "plans": row.plans or "",
        "version": row.version,
    }


def with_update_times(items):
    # Earlier summaries have no timestamp column. Use one query for the last recorded content change.
    changes = Audit.objects.filter(
        object_type="ProjectSummary", object_id__in=[str(item["id"]) for item in items],
        result="success", action__in=("create", "update"),
    ).values_list("object_id").annotate(latest=Max("at"))
    times = {key: at for key, at in changes}
    older = WorkHistory.objects.filter(kind="summary_at", record_id__in=[item["id"] for item in items])
    for pk, at in older.values_list("record_id", "at"):
        times[str(pk)] = max(at, times.get(str(pk), at))
    return [{**item, "updated_at": times[str(item["id"])].isoformat() if str(item["id"]) in times else ""}
            for item in items]


def period(params):
    start, end = (date_field(params.get(key)) for key in ("start_date", "end_date"))
    require(start and end and start <= end, "请选择有效起止日期")
    return start, end


@endpoint("GET")
@transaction.atomic
def overview(request, data, project_id):
    project = Project.objects.get(pk=project_id)
    start, end = period(request.GET)
    window = WorkPeriod(start, end)
    require(start <= window.as_of, "该总结周期尚未开始")
    rows, warnings, _ = quarterly_rows(window, project_id=project.pk)
    result = work_counts(rows, window)
    result.update(overdue=result["late"], warnings=warnings, as_of=window.as_of.isoformat())
    result["events"] = ProjectEvent.objects.filter(
        project=project, occurred_at__gte=window.begin, occurred_at__lt=window.until
    ).count()
    return result


@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def summaries(request, data, project_id=None, pk=None):
    rows = ProjectSummary.objects.select_related("project").filter(
        project__deleted_at__isnull=True
    )
    if request.method == "GET":
        if project_id is not None:
            project = Project.objects.get(pk=project_id)
            rows = rows.filter(project=project)
        if request.GET.get("start_date") or request.GET.get("end_date"):
            start, end = period(request.GET)
            rows = rows.filter(start_date__lte=end, end_date__gte=start)
        if pk is not None:
            return with_update_times([summary_json(rows.get(pk=pk))])[0]
        return with_update_times([summary_json(r) for r in rows.order_by("-end_date", "-pk")])
    require(
        project_id is not None and (request.method == "POST") == (pk is None),
        "无效路径",
        405,
    )
    project = Project.objects.select_for_update().get(pk=project_id)
    permit(can_write_summary(request.user, project))
    row = rows.get(pk=pk, project=project) if pk else ProjectSummary(project=project)
    before = summary_json(row) if pk else None
    if pk:
        version(row, data)
    if request.method == "DELETE":
        audit(request.user, "delete", row, before=before)
        row.delete()
        return None, 204
    dates(row, data, mandatory=True)
    row.progress = text_field(data, "progress", row.progress, limit=5000)
    row.risk = text_field(data, "risk", row.risk, limit=5000)
    row.plans = text_field(data, "plans", row.plans or "", limit=5000)
    require(row.progress or row.risk or row.plans, "请填写项目进展、风险或后续计划")
    if pk:
        save_change(row)
    else:
        row.save()
    result = summary_json(row)
    audit(request.user, "update" if pk else "create", row, before=before, after=result)
    return with_update_times([result])[0], 200 if pk else 201


def copy_to_meeting(meeting, ids):
    require(isinstance(ids, list), "请选择项目总结")
    ids = [integer(i, "summary_ids") for i in ids]
    if not ids:
        return
    rows = list(
        ProjectSummary.objects.select_for_update()
        .select_related("project")
        .filter(
            pk__in=ids, project__deleted_at__isnull=True,
            start_date__lte=meeting.end_date, end_date__gte=meeting.start_date,
        )
    )
    require(
        len(rows) == len(ids) == len({row.project_id for row in rows}),
        "总结已不可用、与会议周期不相交或同一项目重复选择",
        409,
    )
    for row in rows:
        CopiedReport.objects.create(
            meeting=meeting, project=row.project, progress=row.progress, risk=row.risk, plans=row.plans
        )
    meeting.agenda = [
        {"project_id": r.project_id, "minutes": 5}
        for r in sorted(rows, key=lambda r: ids.index(r.pk))
    ]
    meeting.save(update_fields=["agenda"])
