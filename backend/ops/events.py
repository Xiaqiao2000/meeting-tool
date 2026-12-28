from calendar import isleap
from urllib.parse import urlsplit

from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .excel_output import workbook_response
from .http import (
    audit,
    date_field,
    datetime_field,
    endpoint,
    local_date_bounds,
    permit,
    require,
    save_change,
    stamp,
    text_field,
    version,
)
from .models import EventRemediation, Incident, Project, ProjectEvent, RemediationJira
from .projects import project_manager


def event_json(record):
    incident = record.incident
    return {
        "id": record.pk,
        "project_id": record.project_id,
        "title": record.title,
        "description": record.description,
        "detail_url": record.detail_url,
        "recorder": record.recorder.username if record.recorder else "",
        "recorder_name": (record.recorder.first_name or record.recorder.username) if record.recorder else "系统自动采集",
        "source": "collected" if incident else "manual",
        "occurred_at": stamp(timezone.localtime(record.occurred_at)) if record.occurred_at else None,
        "jira_key": incident.jira_key if incident else "",
        "system": record.system,
        "system_ids": incident.system_ids if incident else [],
        "level": incident.level if incident else "",
        "affected_service": incident.affected_service if incident else "",
        "event_reason_type": incident.reason_type if incident else "",
        "handle_process": incident.handle_process if incident else "",
        "updated_at": stamp(record.updated_at),
        "version": record.version,
    }


def detail_url(data, original):
    url = text_field(data, "detail_url", original, limit=2048)
    if url:
        URLValidator(
            schemes=["https", "http"], message="请填写有效的 HTTP 或 HTTPS 网址"
        )(url)
        parts = urlsplit(url)
        require(
            parts.username is None and "\\" not in url,
            "请填写有效的 HTTP 或 HTTPS 网址",
        )
    return url


@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def events(request, data, project_id, pk=None):
    method = request.method
    projects = (
        Project.objects if method == "GET" else Project.objects.select_for_update()
    )
    project = projects.get(pk=project_id)
    require(project.group_id and project.group.kind == "events", "记录不存在", 404)
    rows = ProjectEvent.objects.filter(project=project).select_related("recorder", "incident")
    if method == "GET":
        if pk is not None:
            return event_json(rows.get(pk=pk))
        if request.GET.get("mine") == "1":
            rows = rows.filter(recorder=request.user)
        keyword = request.GET.get("q", "").strip()
        if keyword:
            rows = rows.filter(
                Q(title__icontains=keyword)
                | Q(description__icontains=keyword)
                | Q(incident__jira_key__icontains=keyword)
                | Q(incident__system__icontains=keyword)
                | Q(incident__affected_service__icontains=keyword)
                | Q(recorder__first_name__icontains=keyword)
                | Q(recorder__username__icontains=keyword)
            )
        if request.GET.get("source") in ("manual", "collected"):
            rows = rows.filter(incident__isnull=request.GET["source"] == "manual")
        if request.GET.get("start_date"):
            start = date_field(request.GET["start_date"])
            rows = rows.filter(occurred_at__gte=local_date_bounds(start, start)[0])
        if request.GET.get("end_date"):
            end = date_field(request.GET["end_date"])
            rows = rows.filter(occurred_at__lt=local_date_bounds(end, end)[1])
        return [event_json(record) for record in rows]

    require((method == "POST") == (pk is None), "无效路径", 405)
    permit(request.user.effective_role == "admin" or project.involves(request.user))
    if pk is None:
        record = ProjectEvent(project=project, recorder=request.user)
        before = None
    else:
        # All event writes, including project reassignment, hold the project lock.
        record = rows.get(pk=pk)
        manage_project = project_manager(request.user, project)
        permit(manage_project or record.recorder_id == request.user.pk)
        version(record, data)
        before = event_json(record)
        if record.incident_id:
            require(method == "PATCH" and set(data) == {"version", "occurred_at"}, "采集事件仅支持补录发生时间", 403)
            require(record.occurred_at is None, "故障发生时间已填写，请刷新", 409)
    if method == "DELETE":
        case = getattr(record, "private_remediation", None)
        if case:
            permit(manage_project or case.owner_id == request.user.pk or case.version == 0)
            jobs = RemediationJira.objects.filter(task__remediation=case)
            require(not jobs.exclude(state="failed", jira_key__isnull=True, verify_only=False).exists(),
                    "事件有已提交 Jira 的整改待办，不能删除", 409)
            jobs.delete()
            case.delete()
        audit(request.user, "delete", record, before=before)
        from .sprints import prune_sprint_scope
        prune_sprint_scope(project, request.user, event_id=record.pk)
        record.delete()
        return None, 204
    require(
        "recorder" not in data and "recorder_name" not in data,
        "记录人由登录账号自动填写",
    )
    if "occurred_at" in data:
        record.occurred_at = occurrence(data["occurred_at"])
        require(record.occurred_at, "请填写故障发生时间")
        if record.incident_id:
            # Serialize first fill across project links and collection. Never replace a known time.
            incident = Incident.objects.select_for_update().get(pk=record.incident_id)
            require(incident.occurred_at is None, "故障发生时间已填写，请刷新", 409)
            # Collection from a different project can update this link while we wait.
            current = ProjectEvent.objects.select_for_update().only("version").get(pk=record.pk)
            version(current, data)
            incident.occurred_at = record.occurred_at
            incident.save(update_fields=["occurred_at"])
            linked = ProjectEvent.objects.filter(incident=incident, occurred_at__isnull=True).exclude(pk=pk)
            linked_ids = list(linked.values_list("pk", flat=True))
            if linked_ids:
                from .work_history import capture_event_updates

                linked.update(occurred_at=record.occurred_at, version=F("version") + 1, updated_at=timezone.now())
                capture_event_updates(ProjectEvent.objects.filter(pk__in=linked_ids))
    if not pk:
        require(record.occurred_at, "请填写故障发生时间")
    record.title = text_field(data, "title", record.title, 100, True)
    record.description = text_field(data, "description", record.description, 4000, True)
    record.detail_url = detail_url(data, record.detail_url)
    if pk is None:
        from .incident_report import seed_report_from_event

        record.save()
        EventRemediation.objects.create(
            manual_event=record,
            owner_id=project.reporter_id,
            version=0,
            report_stage="draft",
            report_data=seed_report_from_event(record),
        )
    else:
        save_change(record)
    result = event_json(record)
    audit(
        request.user,
        "create" if pk is None else "update",
        record,
        before=before,
        after=result,
    )
    return result, 201 if pk is None else 200


def occurrence(value):
    return datetime_field(value, "故障发生时间格式无效")


@endpoint("GET")
def export_events(request, data, project_id):
    project = Project.objects.get(pk=project_id, group__kind="events")
    start, end = (date_field(request.GET.get(key)) for key in ("start_date", "end_date"))
    require(start and end and start <= end, "请选择导出起止日期")
    leap_day_in_range = any(isleap(y) and (y, 2, 29) >= (start.year, start.month, start.day)
                            and (y, 2, 29) <= (end.year, end.month, end.day)
                            for y in {start.year, end.year})
    require((end - start).days < 365 + int(leap_day_in_range), "单次导出最多一年")
    begin, until = local_date_bounds(start, end)
    rows = ProjectEvent.objects.filter(project=project, occurred_at__gte=begin, occurred_at__lt=until).select_related(
        "recorder", "incident").order_by("occurred_at", "pk")
    def values():
        for row in rows.iterator(chunk_size=500):
            item = event_json(row)
            yield (project.name, timezone.localtime(row.occurred_at).strftime("%Y-%m-%d %H:%M:%S"),
                   item["title"], item["description"], item["jira_key"], ",".join(item["system_ids"]),
                   item["level"], item["affected_service"], item["handle_process"], item["recorder_name"],
                   item["detail_url"], item["system"])
    return workbook_response("项目事件", ["项目", "故障发生时间", "事件名称", "事件描述", "事件编号", "采集系统ID",
                                        "级别", "业务影响", "处置过程", "记录人", "详情链接", "事件系统"], values())
