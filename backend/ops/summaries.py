from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from .http import (
    audit,
    date_field,
    dates,
    endpoint,
    integer,
    local_date_bounds,
    permit,
    require,
    save_change,
    text_field,
    version,
)
from .models import Audit, CopiedReport, Project, ProjectEvent, ProjectSummary, Todo
from .projects import project_manager


def summary_json(row):
    return {
        "id": row.pk,
        "project_id": row.project_id,
        "project_name": row.project.name,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "progress": row.progress,
        "risk": row.risk,
        "version": row.version,
    }


def with_update_times(items):
    # Earlier summaries have no timestamp column. Use one query for the last recorded content change.
    changes = Audit.objects.filter(
        object_type="ProjectSummary", object_id__in=[str(item["id"]) for item in items],
        result="success", action__in=("create", "update"),
    ).values_list("object_id").annotate(latest=Max("at"))
    times = {key: at.isoformat() for key, at in changes}
    return [{**item, "updated_at": times.get(str(item["id"]), "")} for item in items]


def period(params):
    start, end = (date_field(params.get(key)) for key in ("start_date", "end_date"))
    require(start and end and start <= end, "请选择有效起止日期")
    return start, end


@endpoint("GET")
def overview(request, data, project_id):
    project = Project.objects.get(pk=project_id)
    start, end = period(request.GET)
    begin, until = local_date_bounds(start, end)
    tasks = Todo.objects.filter(milestone__project=project, deleted=False)
    pending = ~Q(status="done")
    result = tasks.aggregate(
        created=Count("id", filter=Q(created_at__gte=begin, created_at__lt=until)),
        completed=Count(
            "id",
            filter=Q(status="done", completed_at__gte=begin, completed_at__lt=until),
        ),
        open=Count("id", filter=pending),
        blocked=Count("id", filter=pending & ~Q(block_reason="")),
        overdue=Count("id", filter=pending & Q(end_date__lt=timezone.localdate())),
    )
    result["events"] = ProjectEvent.objects.filter(
        project=project, occurred_at__gte=begin, occurred_at__lt=until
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
    event_reporter = project.reporter_id == request.user.pk and project.group_id and project.group.kind == "events"
    permit(project_manager(request.user, project) or event_reporter)
    row = rows.get(pk=pk, project=project) if pk else ProjectSummary(project=project)
    before = summary_json(row) if pk else None
    if pk:
        version(row, data)
    if request.method == "DELETE":
        audit(request.user, "delete", row, before=before)
        row.delete()
        return None, 204
    dates(row, data, mandatory=True)
    row.progress = text_field(data, "progress", row.progress)
    row.risk = text_field(data, "risk", row.risk)
    require(row.progress or row.risk, "请填写项目进展或风险")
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
            meeting=meeting, project=row.project, progress=row.progress, risk=row.risk
        )
    meeting.agenda = [
        {"project_id": r.project_id, "minutes": 5}
        for r in sorted(rows, key=lambda r: ids.index(r.pk))
    ]
    meeting.save(update_fields=["agenda"])
