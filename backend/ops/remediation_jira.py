"""Create one Jira issue per shared remediation task through the existing adapters."""
import uuid
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .http import audit, date_field, endpoint, permit, require, version
from .jira import (
    RefreshSummary,
    check_create_meeting,
    create_fields,
    execute,
    gateway_todo_uses_key,
    optional_description,
    project_assignee,
    refresh_gateway_issue,
)
from .jira_client import Client, JiraError
from .jira_create_api import PROJECT_KEY_PATTERN, create_issue, create_url_configured, direct_configured, gateway_enabled
from .models import Project, RemediationJira
from .remediation import assignee, can_manage, changed, source_and_case
from .runtime_log import event, request_id


EVENT_DEFAULT_CATEGORY = "脚本开发"


def event_create_fields(source, owner, user, options, start, end):
    """Accept the selected ID or a collected ID. Display names must first be resolved by the picker."""
    require(isinstance(options, dict), "建单选项格式无效")
    if "project_key" in options:
        project_key = options["project_key"]
        require(isinstance(project_key, str) and project_key.strip(), "请选择事件对应的 Jira 系统")
    else:
        project_key = (source.system or "").strip()
        require(PROJECT_KEY_PATTERN.fullmatch(project_key), "请选择事件对应的 Jira 系统")
    raw_cat = options.get("category")
    require(raw_cat is None or isinstance(raw_cat, str), "运维支持分类格式无效")
    category = raw_cat.strip() if isinstance(raw_cat, str) and raw_cat.strip() else EVENT_DEFAULT_CATEGORY
    return create_fields(owner, source.project, user, {**options, "project_key": project_key, "category": category}, start, end)


@endpoint("POST")
def submit(request, data, project_id, pk, task_id):
    require(task_id <= 2**63 - 1, "待办不存在", 404)
    retrying = data.get("retry", False)
    options = data.get("options", {})
    require(type(retrying) is bool and isinstance(options, dict), "建单选项格式无效")
    # The hint must not establish the write transaction's REPEATABLE READ snapshot.
    origin_id = None
    if retrying:
        origin_id = RemediationJira.objects.filter(task_id=task_id, state="failed", verify_only=False).values_list(
            "payload__project_id", flat=True
        ).first()
    return _submit(request, data, project_id, pk, task_id, retrying, options, origin_id)


@transaction.atomic
def _submit(request, data, project_id, pk, task_id, retrying, options, origin_id):
    meeting = None if retrying else check_create_meeting(data, project_id, request.user)
    if origin_id and origin_id != project_id:
        # Lock both rows in collection order, even during a group switch or restore.
        # The source and frozen origin are checked for eligibility below.
        list(Project.all_objects.select_for_update().filter(pk__in=(project_id, origin_id))
             .order_by("pk").values_list("pk", flat=True))
    source, case = source_and_case(project_id, pk, write=True)
    require(case is not None, "待办不存在", 404)
    task = case.tasks.select_for_update().get(pk=task_id)
    permit(meeting or can_manage(request.user, source, case) or task.assignee_id == request.user.pk)
    job = RemediationJira.objects.select_for_update().filter(task=task).first()
    queued = False
    if job:
        if retrying and (job.state == "failed" or (job.state == "uncertain" and not job.jira_gateway)):
            if job.state == "failed" and not job.verify_only:
                # A different project may display this task. The frozen request belongs to its original link.
                frozen_id = job.payload.get("project_id")
                require(frozen_id in (project_id, origin_id), "原建单项目已变化，请刷新后重试", 409)
                origin = Project.objects.filter(pk=frozen_id, group__kind="events").first()
                require(origin and (origin.pk == project_id or (
                    source.incident_id and origin.events.filter(incident_id=source.incident_id).exists()
                )), "原建单项目已移除，请先恢复项目或事件关联", 409)
                if job.jira_gateway:
                    project_assignee(job.payload.get("jira_assignee"), origin, request.user)
                else:
                    assignee(request.user, job.payload.get("assignee"), None)
            require(job.jira_gateway or direct_configured(), "Jira 直连尚未配置，请联系管理员配置后重试")
            job.verify_only = job.verify_only or job.state == "uncertain"
            job.state, job.detail = "queued", ""
            job.save()
            queued = True
    else:
        require(not retrying, "没有可重试的 Jira 建单记录")
        version(task, data)
        gateway = gateway_enabled()
        payload = {"title": task.title, "description": source.title, "assignee": task.assignee.username,
                   "transition": "done" if task.done else None, "_request_id": request_id.get(), "project_id": project_id}
        if gateway:
            require(create_url_configured(), "生产 Jira 建单地址待配置，当前可预览填写")
            start = date_field(options.get("start_date"))
            end = task.due_date or date_field(options.get("end_date"))
            if task.due_date and options.get("end_date"):
                require(task.due_date == date_field(options["end_date"]), "待办截止日期已变更，请刷新后确认", 409)
            require(not (start and end and start > end), "截止日期不能早于开始日期")
            payload.update(event_create_fields(source, task.assignee.username, request.user, options, start, end))
            if task.due_date is None:
                task.due_date = end
                task.version += 1
                task.save(update_fields=["due_date", "version"])
                changed(case)
                audit(request.user, "update", task, before={"due_date": None, "project_id": project_id},
                      after={"due_date": end.isoformat(), "project_id": project_id})
        else:
            require(set(options) <= {"description"}, "建单接口配置已变化，请刷新")
            require(direct_configured(), "Jira 直连尚未配置，请联系管理员配置后重试")
            description = optional_description(options)
            if description is not None:
                payload["description"] = description
            if meeting:
                project_assignee(task.assignee.username, source.project, request.user)
            else:
                assignee(request.user, task.assignee.username, None)
        job = RemediationJira.objects.create(task=task, jira_gateway=gateway, payload=payload)
        queued = True
    if queued:
        after = {"project_id": project_id}
        if meeting:
            after["meeting_id"] = meeting.pk
        audit(request.user, "jira_retry" if retrying else "jira_submit", task, after=after)
    state = {"running": "pending", "synced": "linked", "uncertain": "failed"}.get(job.state, job.state)
    return {"todo_id": task.pk, "state": state, "error": job.detail}, 202


def next_remediation_job(client_factory=Client):
    eligible = Q(state="queued") | Q(state="running", updated_at__lt=timezone.now() - timedelta(minutes=10))
    with transaction.atomic():
        job = RemediationJira.objects.select_for_update().filter(eligible).order_by("pk").first()
        if not job:
            return False
        if job.state == "running":
            job.verify_only = True
        token = uuid.uuid4()
        job.state, job.claim = "running", token
        job.save()
    state, message, key, reason = "synced", "", None, None
    fields = {}
    try:
        if job.jira_gateway:
            key = create_issue(job, request_id=job.link_label.hex)
        else:
            key, baseline, fields["jira_status"] = execute(job, client_factory(), target=job)
            fields["jira_assignee_account"] = (baseline.get("assignee") or {}).get("name") or ""
    except JiraError as exc:
        reason = exc.reason
        state, message = ("uncertain" if exc.uncertain or job.verify_only else "failed"), str(exc)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        state, message = "uncertain", "Jira 返回结构无法确认，请核对工单"
    with transaction.atomic():
        job = RemediationJira.objects.select_for_update().get(pk=job.pk)
        if job.claim != token:
            return True
        if state == "synced":
            try:
                with transaction.atomic():
                    if job.jira_gateway and gateway_todo_uses_key(key):
                        raise IntegrityError("工单已关联普通待办")
                    RemediationJira.objects.filter(pk=job.pk).update(jira_key=key, **fields)
                    job.jira_key = key
            except IntegrityError:
                state, message = "uncertain", f"Jira 返回的工单号 {key} 已被使用，请人工核对"
        job.state = state
        job.detail = message[:300]
        job.save(update_fields=["state", "detail", "updated_at"])
        audit("jira-worker", "jira_" + state, job.task, result="success" if state == "synced" else "failed",
              after={"action": "create", "jira_key": key, "detail": job.detail, "project_id": job.payload.get("project_id")})
    event("worker", "remediation_jira.result", "INFO" if state == "synced" else "ERROR",
          task_id=job.task_id, result=state, reason=reason,
          request_id=job.payload.get("_request_id"), job_ref=job.link_label.hex)
    if job.jira_gateway and state == "synced":
        # Commit the link before querying. The periodic worker can resume a lost readback.
        report = RefreshSummary("remediation_readback")
        refresh_gateway_issue(job, report)
        report.finish()
    return True
