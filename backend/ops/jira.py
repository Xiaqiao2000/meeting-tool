import re
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import timedelta
from itertools import chain
from typing import ClassVar
from urllib.parse import quote

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .http import Problem, audit, boolean, dates, endpoint, integer, require, save_change
from .jira_client import Client, JiraError, business_fields
from .jira_create_api import (
    DEFAULT_PROJECT_KEY,
    PROJECT_KEY_PATTERN,
    READBACK_FAILED,
    SUPPORT_CATEGORIES,
    create_issue,
    create_url_configured,
    direct_configured,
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
        "create_url_configured": create_url_configured() if gateway_enabled() else direct_configured(),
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


def optional_description(options):
    if "description" not in options:
        return None
    desc = options["description"]
    require(isinstance(desc, str), "工单描述格式无效")
    desc = desc.replace("\r\n", "\n").strip()
    require(len(desc) <= 10000 and "\x00" not in desc, "工单描述不能超过 10,000 字且不能包含空字符")
    return desc


def create_fields(assignee, project, user, options, start, end):
    require(
        start and end, "请先补全待办的计划开始日和截止日，再提交生产 Jira"
    )
    project_key = options.get("project_key", "")
    require(isinstance(project_key, str), "系统ID格式无效")
    project_key = project_key.strip().upper() or DEFAULT_PROJECT_KEY
    require(
        PROJECT_KEY_PATTERN.fullmatch(project_key),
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
    result = {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "jira_assignee": owner,
        "reporter": user.username,
        "original_estimate": hours + "h",
        "category": category,
        "project_key": project_key,
    }
    desc = optional_description(options)
    if desc is not None:
        result["description"] = desc
    return result


def operate(request, data, retrying):
    ids = data.get("todo_ids")
    require(isinstance(ids, list) and 0 < len(ids) <= 200, "请选择 1 至 200 条待办")
    open_only = not retrying and boolean(data.get("open_only", False), "open_only")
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
    can_create = create_url_configured() if gateway else direct_configured()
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
            # 勾选到提交之间可能已被他人完成，在待办行锁内复核。行内单条建单独立。
            if open_only and t.status == "done":
                results.append({"todo_id": i, "state": "failed", "error": "待办已完成，已跳过，请重新勾选"})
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
                if not t.jira_gateway and not (direct_configured() if gateway else can_create):
                    results.append({"todo_id": i, "state": "failed", "error": "Jira 直连尚未配置，请联系管理员配置后重试"})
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
                        row_options = options.get(str(i), {})
                        require(set(row_options) <= {"description"}, "建单接口配置已变化，请刷新")
                        require(can_create, "Jira 直连尚未配置，请联系管理员配置后重试")
                        project_assignee(t.assignee.username, project, request.user)
                        desc = optional_description(row_options)
                        if desc is not None:
                            fields = {"description": desc}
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


def gateway_todo_uses_key(key):
    # Both writers acquire the ordinary Todo key before the RemediationJira key.
    # On MySQL these locking reads see current rows even under repeatable read.
    return Todo.objects.select_for_update().filter(jira_key=key, jira_gateway=True).exists()


def save_todo_jira_fields(todo, fields):
    """Persist under the caller's transaction. A cross-table conflict rolls back the link."""
    todo.save(update_fields=fields)
    if todo.jira_gateway and todo.jira_key and RemediationJira.objects.select_for_update().filter(
        jira_key=todo.jira_key
    ).exists():
        raise IntegrityError("工单已关联整改待办")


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
    # Finalize SDK deletes in project -> todo -> job lock order, after the remote call.
    delete_project_id = t.milestone.project_id if result and job.action == "delete" else None
    with transaction.atomic():
        if delete_project_id is not None:
            project = Project.all_objects.select_for_update().get(pk=delete_project_id)
        t = Todo.objects.select_for_update().get(pk=candidate["todo_id"])
        job = JiraJob.objects.select_for_update().get(pk=candidate["id"])
        if job.claim != token:
            return True
        if result:
            t.jira_key, t.jira_baseline, t.jira_status = result
            fields = ["jira_key", "jira_baseline", "jira_status"]
            if job.action == "delete":
                t.deleted = True
                fields.append("deleted")
            try:
                with transaction.atomic():
                    save_todo_jira_fields(t, fields)
            except IntegrityError:
                if job.action != "create":
                    raise
                state, message = (
                    "uncertain",
                    f"Jira 返回的工单号 {result[0]} 无法关联，请人工核对",
                )
                t.refresh_from_db()
                if t.jira_gateway:
                    job.payload["_reported_key"] = result[0]
                reason = "key_conflict"
            if job.action == "delete":
                from .sprints import prune_sprint_scope
                prune_sprint_scope(project, "jira-worker", todo_id=t.pk)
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


GATEWAY_CONCURRENCY = 4
GATEWAY_FIELDS = ("jira_status", "jira_assignee_account", "jira_assignee_name")


def gateway_lookup(key):
    # Network threads receive only a key. ORM and summary mutations stay on the caller.
    try:
        return issue_status(key), None
    except JiraError as exc:
        return None, exc.reason


def apply_gateway_result(targets, report, fields, failure):
    report.checked += 1
    if failure:
        report.failed(failure, targets[0].jira_key)
    for t in targets:
        remediation = isinstance(t, RemediationJira)
        error_field = "detail" if remediation else "sync_error"
        previous_error = getattr(t, error_field)
        if failure:
            if previous_error:
                continue
            changes = {error_field: READBACK_FAILED}
        else:
            changes = {k: v for k, v in fields.items() if getattr(t, k) != v}
            if previous_error == READBACK_FAILED:
                changes[error_field] = ""
            if not changes:
                continue
        if remediation:
            rows = RemediationJira.objects.filter(pk=t.pk, state="synced")
        else:
            if failure and t.sync_state != "synced":
                continue
            rows = Todo.objects.filter(pk=t.pk, deleted=False, sync_state=t.sync_state)
        # A first readback or a new association may have won while this request was in flight.
        original = {k: getattr(t, k) for k in GATEWAY_FIELDS}
        if not failure and not previous_error:
            # A valid response can supersede a concurrent failure for this same snapshot.
            original[error_field + "__in"] = ("", READBACK_FAILED)
            changes[error_field] = ""
        else:
            original[error_field] = previous_error
        updated = rows.filter(jira_gateway=t.jira_gateway if remediation else True,
                              jira_key=t.jira_key, **original).update(**changes)
        if updated and not failure:
            report.changed += 1


def refresh_gateway_issue(t, report):
    apply_gateway_result([t], report, *gateway_lookup(t.jira_key))


def linked_todos(*, gateway=None):
    # Completed tasks can keep a real link after switching to an event group.
    # Do not query orphaned issue keys on unlinked legacy event milestones.
    rows = Todo.objects.filter(
        ~Q(milestone__project__group__kind="events") | Q(status="done", sync_state="synced"),
        deleted=False, milestone__deleted=False, milestone__project__deleted_at__isnull=True,
        jira_key__isnull=False,
    ).exclude(jira_key="")
    return rows if gateway is None else rows.filter(jira_gateway=gateway)


def gateway_links():
    linked = linked_todos(gateway=True).only("jira_key", "sync_state", "sync_error", *GATEWAY_FIELDS)
    remediations = RemediationJira.objects.filter(
        Q(jira_gateway=True) | Q(payload__manual_gateway=True),
        task__in=visible_tasks(), state="synced", jira_key__isnull=False
    ).only("jira_key", "detail", "jira_gateway", *GATEWAY_FIELDS)
    return linked, remediations


def refresh_gateway_statuses(stop=None):
    report = RefreshSummary("gateway")
    linked, remediations = gateway_links()
    by_key = {}
    for t in chain(linked.iterator(), remediations.iterator()):
        by_key.setdefault(t.jira_key, []).append(t)

    # Keep at most one window in flight. A slow request never holds up faster results.
    keys = iter(by_key)
    pending = {}
    with ThreadPoolExecutor(max_workers=GATEWAY_CONCURRENCY) as pool:
        while stop is None or not stop.is_set():
            while len(pending) < GATEWAY_CONCURRENCY:
                key = next(keys, None)
                if key is None:
                    break
                pending[pool.submit(gateway_lookup, key)] = key
            if not pending:
                break
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                key = pending.pop(future)
                apply_gateway_result(by_key[key], report, *future.result())
    report.finish()
    return bool(report.failures)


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
    linked = linked_todos(gateway=False)
    remediations = RemediationJira.objects.filter(
        # A manually entered key has no SDK-generated association label.
        Q(payload__manual_bind__isnull=True) | Q(payload__manual_bind=False),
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
