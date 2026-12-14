import re
import uuid
from collections import Counter
from datetime import timedelta
from itertools import chain
from typing import ClassVar
from urllib.parse import quote

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .http import Problem, audit, dates, endpoint, integer, require, save_change
from .jira_client import Client, JiraError, business_fields
from .jira_create_api import (
    DEFAULT_PROJECT_KEY,
    SUPPORT_CATEGORIES,
    create_issue,
    create_url_configured,
    gateway_enabled,
    issue_status,
)
from .jira_permissions import can_manage_jira
from .models import JiraJob, Meeting, Person, Project, RemediationJira, Todo
from .projects import check_meeting, is_live_host, queue_job
from .remediation import visible_tasks
from .runtime_log import event, request_id, safe_issue_key


@endpoint("GET")
def create_options(request, data):
    return {
        "categories": SUPPORT_CATEGORIES,
        "default_project_key": DEFAULT_PROJECT_KEY,
        "create_url_configured": create_url_configured(),
    }


def fill_missing_dates(todo, options):
    additions = {}
    for field, label in (("start_date", "开始日期"), ("end_date", "截止日期")):
        if field not in options:
            continue
        value = options[field]
        require(
            isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value),
            f"{label}格式应为 YYYY-MM-DD",
        )
        current = getattr(todo, field)
        if current is None:
            additions[field] = value
        else:
            require(current.isoformat() == value, f"{label}已变更，请刷新状态后确认")
    dates(todo, additions)
    return additions


def check_create_meeting(data, project_id, user):
    # Lock the meeting before the project, just like other in-meeting writes.
    meeting = check_meeting(data, project_id)
    if meeting:
        require(is_live_host(meeting, user), "仅进行中的本场会议主持人可代建 Jira", 403)
    return meeting


def project_assignee(owner, project, user):
    require(isinstance(owner, str), "请选择该项目的在用人员")
    members = Person.objects.filter(is_active=True).exclude(role="pending").filter(
        Q(pk=project.reporter_id) | Q(followed=project)
    )
    if user.effective_role != "admin":
        members = members.exclude(username="admin")
    account = members.select_for_update().filter(username=owner).values_list("username", flat=True).first()
    require(account and account.casefold() == owner.casefold(), "请选择该项目的在用人员")
    return account


def create_fields(assignee, project, user, options, start, end):
    require(
        start and end, "请先补全待办的计划开始日和截止日，再提交生产 Jira"
    )
    project_key = options.get("project_key", "")
    require(isinstance(project_key, str), "系统ID格式无效")
    project_key = project_key.strip().upper() or DEFAULT_PROJECT_KEY
    require(
        len(project_key) <= 98 and re.fullmatch(r"[A-Z][A-Z0-9_]*", project_key),
        "系统ID须以字母开头，使用字母、数字或下划线",
    )
    category = options.get("category")
    require(category in SUPPORT_CATEGORIES, "请选择运维支持分类")
    owner = project_assignee(options.get("assignee", assignee), project, user)
    hours = options.get("estimate_hours")
    hours = "2" if hours in (None, "") else str(hours).strip()
    require(
        len(hours) <= 16
        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", hours)
        and any(c in "123456789" for c in hours),
        "预估工时请填写大于零的小时数",
    )
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "jira_assignee": owner,
        "reporter": user.username,
        "original_estimate": hours + "h",
        "category": category,
        "project_key": project_key,
    }


def operate(request, data, retrying):
    ids = data.get("todo_ids")
    require(isinstance(ids, list) and 0 < len(ids) <= 200, "请选择 1 至 200 条待办")
    for i in ids:
        integer(i, "todo_id")
    selected = {str(i) for i in ids}
    options = data.get("options", {})
    require(
        isinstance(options, dict)
        and all(k in selected and isinstance(v, dict) for k, v in options.items()),
        "建单选项与所选待办不符",
    )
    gateway = gateway_enabled()
    can_create = gateway and create_url_configured()
    results = []
    jobs = {}
    project_ids = dict(Todo.objects.filter(pk__in=ids, deleted=False).values_list("pk", "milestone__project_id"))
    for i in dict.fromkeys(ids):
        with transaction.atomic():
            pid = project_ids.get(i)
            try:
                meeting = None if retrying else check_create_meeting(data, pid, request.user)
            except Meeting.DoesNotExist:
                results.append({"todo_id": i, "state": "failed", "error": "会议不存在或已作废"})
                continue
            except Problem as exc:
                results.append({"todo_id": i, "state": "failed", "error": str(exc)})
                continue
            project = Project.objects.select_for_update().filter(pk=pid).first()
            t = Todo.objects.select_for_update().filter(
                pk=i, deleted=False, milestone__project_id=pid, milestone__deleted=False
            ).first() if project else None
            # A batch spans multiple transactions, while request.user is cached for the whole request.
            if not Person.objects.select_for_update().filter(
                pk=request.user.pk, is_active=True, role=request.user.role
            ).exists():
                results.append({"todo_id": i, "state": "failed", "error": "账号权限已变化，请刷新后重试"})
                continue
            host_create = (
                meeting is not None and t is not None and not t.jira_key
                and (not project.group_id or project.group.kind != "events")
            )
            if not t or not (host_create or can_manage_jira(request.user, t, project)):
                results.append(
                    {"todo_id": i, "state": "failed", "error": "待办不存在或无权操作"}
                )
                continue
            job = (
                JiraJob.objects.filter(todo=t)
                .exclude(state="done")
                .order_by("pk")
                .first()
            )
            added_dates = {}
            if retrying and job and t.jira_gateway and job.state == "uncertain":
                results.append({"todo_id": i, "state": "failed", "error": t.sync_error})
                continue
            if retrying and job and job.state in ("failed", "uncertain"):
                if job.action == "create" and job.state == "failed" and not job.verify_only:
                    try:
                        project_assignee(job.payload.get("jira_assignee" if t.jira_gateway else "assignee"),
                                         project, request.user)
                    except Problem as exc:
                        results.append({"todo_id": i, "state": "failed", "error": str(exc)})
                        continue
                job.verify_only = job.verify_only or (job.state == "uncertain")
                job.state = "queued"
                if request_id.get():
                    job.payload["_request_id"] = request_id.get()
                job.save()
                t.sync_state, t.sync_error = "queued", ""
                t.save(update_fields=["sync_state", "sync_error"])
                state = "queued"
            elif job:
                state = "failed" if job.state in ("uncertain", "failed") else "pending"
            elif t.jira_key:
                state = "linked"
            elif retrying:
                state = "failed"
            else:
                fields = None
                try:
                    if gateway:
                        require(can_create, "生产 Jira 建单地址待配置，当前可预览填写")
                        row_options = options.get(str(i), {})
                        added_dates = fill_missing_dates(t, row_options)
                        fields = create_fields(t.assignee.username, project, request.user, row_options, t.start_date, t.end_date)
                    else:
                        require(str(i) not in options, "建单接口配置已变化，请刷新")
                        project_assignee(t.assignee.username, project, request.user)
                except Problem as exc:
                    results.append({"todo_id": i, "state": "failed", "error": str(exc)})
                    continue
                if gateway:
                    t.jira_gateway = True
                    if added_dates:
                        save_change(t)
                    else:
                        t.save(update_fields=["jira_gateway"])
                job = queue_job(
                    t,
                    "create",
                    "done" if t.status == "done" else None,
                    create_fields=fields,
                )
                state = "queued"
            if job:
                jobs[i] = job.pk
            if state == "queued":
                audit(
                    request.user, "jira_retry" if retrying else "jira_submit", t,
                    before=dict.fromkeys(added_dates) if added_dates else None,
                    after={**added_dates, "meeting_id": meeting.pk} if meeting else added_dates or None,
                )
            results.append({"todo_id": i, "state": state, "error": t.sync_error})
    event("web", "jira.batch", request_id=request_id.get(),
          action="retry" if retrying else "submit", counts=dict(Counter(r["state"] for r in results)),
          jobs_by_todo=jobs)
    return results, 202


@endpoint("POST")
def submit(request, data):
    return operate(request, data, False)


@endpoint("POST")
def retry(request, data):
    return operate(request, data, True)


def local_status(remote):
    status = remote["status"]["name"]
    if not isinstance(status, str) or not status.strip() or len(status) > 100:
        raise ValueError("invalid Jira status")
    return status


def execute(job, client, *, target=None):
    t = job.todo if target is None else target
    label = "ops-meeting-" + t.link_label.hex
    key = t.jira_key
    payload = job.payload
    fields = {
        "summary": payload["title"],
        "description": payload["description"],
    }
    if job.action == "create":
        key = client.find(label)
        if not key:
            if job.verify_only:
                raise JiraError("创建结果待核实，暂未查到相同标识的 Jira", True)
            accounts = client.config.get("assigneeAccounts", {})
            fields["assignee"] = {"name": accounts.get(payload["assignee"], payload["assignee"])}
            key = client.create(label, fields)
    try:
        remote = client.read(key, label)
    except JiraError as exc:
        if job.action == "create":
            raise JiraError(str(exc), True, reason=exc.reason) from None
        raise
    path = "/issue/" + quote(key, safe="")
    if job.action == "delete":
        if t.jira_baseline and business_fields(remote) != t.jira_baseline:
            raise JiraError("Jira 内容已在外部修改，请先核对")
        client.request("DELETE", path, expected=204)
        return key, {}, ""
    if job.action == "update":
        current = business_fields(remote)
        if t.jira_baseline and current["assignee"] != t.jira_baseline.get("assignee"):
            raise JiraError("Jira 经办人已在外部变更，请先核对")
        if any(current[k] != v for k, v in fields.items()):
            if current != t.jira_baseline:
                raise JiraError("Jira 内容已在外部修改，请先核对")
            client.request("PUT", path, {"fields": fields}, 204)
    if payload.get("transition"):
        try:
            client.transition(key, remote, payload["transition"] == "done")
        except JiraError as exc:
            # A create has already returned a key. A failed follow-up cannot authorize another POST.
            if job.action == "create":
                raise JiraError(str(exc), True, reason=exc.reason) from exc
            raise
    # An unsuccessful readback after a successful create must stay in reconciliation mode.
    try:
        remote = client.read(key, label)
    except JiraError as exc:
        raise JiraError(str(exc), True, reason=exc.reason) from None
    return key, business_fields(remote), local_status(remote)


def next_job(client_factory=Client, *, readbacks=None):
    previous = JiraJob.objects.filter(
        todo_id=OuterRef("todo_id"), pk__lt=OuterRef("pk")
    ).exclude(state="done")
    deadline = timezone.now() - timedelta(minutes=10)
    eligible = Q(state="queued") | Q(state="running", updated_at__lt=deadline)
    candidate = (
        JiraJob.objects.filter(eligible)
        .filter(~Exists(previous))
        .order_by("pk")
        .values("id", "todo_id")
        .first()
    )
    if not candidate:
        return False
    with transaction.atomic():
        t = Todo.objects.select_for_update().get(pk=candidate["todo_id"])
        job = (
            JiraJob.objects.select_for_update()
            .filter(eligible, pk=candidate["id"])
            .first()
        )
        if not job:
            return True
        if job.state == "running":
            job.verify_only = True
        token = uuid.uuid4()
        job.state, job.claim = "running", token
        job.save()
        t.sync_state = "running"
        t.save(update_fields=["sync_state"])
    state, message, result, reason = "done", "", None, None
    try:
        if t.jira_gateway:
            if job.action != "create":
                raise JiraError("生产 Jira 目前仅接入建单与查询接口")
            result = create_issue(job), {}, ""
        else:
            result = execute(job, client_factory())
    except JiraError as exc:
        reconcile = exc.uncertain or (job.action == "create" and job.verify_only)
        state, message = ("uncertain" if reconcile else "failed"), str(exc)
        reason = exc.reason
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        state, message = "uncertain", "Jira 返回结构无法确认，请核对后回查"
        reason = "response_schema"
    with transaction.atomic():
        t = Todo.objects.select_for_update().get(pk=candidate["todo_id"])
        job = JiraJob.objects.select_for_update().get(pk=candidate["id"])
        if job.claim != token:
            return True
        if result:
            t.jira_key, t.jira_baseline, t.jira_status = result
            t.deleted = job.action == "delete"
            try:
                with transaction.atomic():
                    t.save(
                        update_fields=[
                            "jira_key",
                            "jira_baseline",
                            "jira_status",
                            "deleted",
                        ]
                    )
            except IntegrityError:
                if job.action != "create":
                    raise
                state, message = (
                    "uncertain",
                    f"Jira 返回的工单号 {result[0]} 无法关联，请人工核对",
                )
                t.refresh_from_db()
                reason = "key_conflict"
        ref = job.payload.get("_request_id", "")
        if state != "done":
            suffix = f"（排查编号 {ref or 'job-' + str(job.pk)}）"
            message = message[:300 - len(suffix)] + suffix
        job.state, job.detail = state, message
        job.save()
        pending = JiraJob.objects.filter(todo=t, state="queued").exists()
        t.sync_state = ("queued" if pending else "synced") if state == "done" else state
        t.sync_error = message
        t.save(update_fields=["sync_state", "sync_error"])
        if state != "done" or job.action in ("create", "delete"):
            audit(
                "jira-worker",
                "jira_" + state,
                t,
                result="success" if state == "done" else "failed",
                after={"action": job.action, "jira_key": t.jira_key, "detail": message},
            )
    event("worker", "jira.job_result", "INFO" if state == "done" else "ERROR",
          request_id=ref, job_id=job.pk, job_ref=f"job-{job.pk}", todo_id=t.pk, action=job.action,
          result=state, reason=reason, jira_key=safe_issue_key(t.jira_key),
          gateway_request_id=t.link_label.hex if t.jira_gateway and job.action == "create" else None)
    if t.jira_gateway and state == "done":
        report = readbacks if readbacks is not None else RefreshSummary("readback")
        refresh_gateway_issue(t, report)
        if readbacks is None:
            report.finish()
    return True


class RefreshSummary:
    previous_failures: ClassVar[set[str]] = set()

    def __init__(self, source):
        self.source = source
        self.checked = self.changed = 0
        self.failures = Counter()
        self.examples = []

    def failed(self, reason, key=None):
        self.failures[reason] += 1
        if key and len(self.examples) < 3:
            self.examples.append(safe_issue_key(key))

    def finish(self):
        if self.failures:
            self.previous_failures.add(self.source)
        elif self.checked and self.source in self.previous_failures:
            self.previous_failures.remove(self.source)
            event("worker", "jira.refresh_recovered", source=self.source, checked=self.checked,
                  changed=self.changed)
            return
        elif not self.changed:
            return
        event("worker", "jira.refresh", "WARNING" if self.failures else "INFO", source=self.source,
              checked=self.checked, changed=self.changed, failures=dict(self.failures), examples=self.examples)


def refresh_gateway_issue(t, report):
    report.checked += 1
    try:
        fields = issue_status(t.jira_key)
    except JiraError as exc:
        report.failed(exc.reason, t.jira_key)
        return
    if isinstance(t, RemediationJira):
        rows = RemediationJira.objects.filter(pk=t.pk, state="synced")
    else:
        rows = Todo.objects.filter(pk=t.pk, deleted=False)
    updated = rows.filter(jira_gateway=True, jira_key=t.jira_key).update(**fields)
    if updated and any(getattr(t, field) != value for field, value in fields.items()):
        report.changed += 1


def refresh_gateway_statuses():
    report = RefreshSummary("gateway")
    for t in Todo.objects.filter(
        deleted=False, milestone__project__deleted_at__isnull=True, jira_gateway=True, jira_key__isnull=False
    ).exclude(milestone__project__group__kind="events").iterator():
        refresh_gateway_issue(t, report)
    for job in RemediationJira.objects.filter(
        task__in=visible_tasks(), state="synced", jira_gateway=True, jira_key__isnull=False
    ).iterator():
        refresh_gateway_issue(job, report)
    report.finish()


def local_issue_fields(remote):
    fields = {"jira_status": local_status(remote)}
    if "assignee" in remote:
        actor = remote["assignee"]
        account = "" if actor is None else actor["name"]
        name = "未分配" if actor is None else actor.get("displayName", "")
        if not (isinstance(account, str) and len(account) <= 150 and isinstance(name, str) and len(name) <= 255):
            raise ValueError("invalid Jira assignee")
        if actor is not None and not account.strip():
            raise ValueError("missing Jira account")
        fields.update(jira_assignee_account=account, jira_assignee_name=name)
    return fields


def refresh_statuses(client=None):
    report = RefreshSummary("local")
    linked = Todo.objects.filter(
        deleted=False, milestone__project__deleted_at__isnull=True, jira_gateway=False, jira_key__isnull=False
    ).exclude(milestone__project__group__kind="events")
    remediations = RemediationJira.objects.filter(
        task__in=visible_tasks(), state="synced", jira_gateway=False, jira_key__isnull=False
    )
    for t in chain(linked.iterator(), remediations.iterator()):
        report.checked += 1
        try:
            if client is None:
                client = Client()
            remote = client.read(t.jira_key, "ops-meeting-" + t.link_label.hex)
            fields = local_issue_fields(remote)
        except JiraError as exc:
            report.failed(exc.reason, t.jira_key)
            if client is None:
                break
            continue
        except (KeyError, TypeError, ValueError, AttributeError):
            report.failed("response_schema", t.jira_key)
            continue
        if isinstance(t, RemediationJira):
            rows = RemediationJira.objects.filter(pk=t.pk, state="synced")
        else:
            rows = Todo.objects.filter(pk=t.pk, deleted=False)
        updated = rows.filter(jira_gateway=False, jira_key=t.jira_key).update(**fields)
        if updated and any(getattr(t, key) != value for key, value in fields.items()):
            report.changed += 1
    report.finish()
