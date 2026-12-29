"""Explicit reconciliation of uncertain ordinary-todo gateway creates."""

import re
import time
import uuid

from django.core import signing
from django.db import IntegrityError, transaction
from django.views.decorators.cache import never_cache

from .http import Problem, audit, endpoint, manager, permit, require, text_field
from .jira import project_assignee, save_todo_jira_fields
from .jira_client import JiraError
from .jira_create_api import PROJECT_KEY_PATTERN, create_url_configured, verification_issue
from .jira_permissions import can_manage_jira
from .models import JiraJob, Person, Project, RemediationJira, Todo
from .runtime_log import request_id

SALT = "ops.jira.verify.v1"
STALE = "建单请求已变化或核实已过期，请刷新后重新核实"


def _pending(user, pk, project_id, *, lock=False):
    # Same lock order as submit. Resolve the project ID before the transaction so
    # that waiting for a project lock does not pin a stale repeatable-read snapshot.
    def rows(model):
        return model.objects.select_for_update() if lock else model.objects

    project = rows(Project).get(pk=project_id)
    todo = rows(Todo).get(pk=pk, deleted=False, milestone__deleted=False, milestone__project=project)
    actor = rows(Person).filter(pk=user.pk, role=user.role, is_active=True).first()
    permit(actor and manager(actor) and can_manage_jira(actor, todo, project))
    require(not project.archived_at and project.status not in ("completed", "paused")
            and not (project.group_id and project.group.kind == "events"), "仅可处理在用普通项目的待办", 409)
    require(todo.jira_gateway and not todo.jira_key and todo.sync_state == "uncertain", STALE, 409)
    jobs = list(rows(JiraJob).filter(todo=todo).exclude(state="done").order_by("pk")[:2])
    require(len(jobs) == 1 and jobs[0].action == "create" and jobs[0].state == "uncertain", STALE, 409)
    job = jobs[0]
    payload = job.payload
    require(isinstance(payload, dict) and isinstance(payload.get("project_key"), str)
            and PROJECT_KEY_PATTERN.fullmatch(payload["project_key"])
            and isinstance(payload.get("description"), str)
            and all(isinstance(payload.get(k), str) and payload[k].strip() for k in
                    ("title", "jira_assignee", "reporter", "category", "start_date", "end_date", "original_estimate")),
            "原建单信息不完整，请核对建单记录", 409)
    return project, todo, job


def _snapshot(user, project, todo, job):
    return {
        "actor": user.pk, "todo": todo.pk, "version": todo.version, "project": project.pk,
        "job": job.pk, "attempt": job.updated_at.isoformat(), "request": todo.link_label.hex,
    }


def _claim(data):
    token = data.get("token")
    require(isinstance(token, str) and token.isascii() and 0 < len(token) <= 8192, STALE, 409)
    try:
        return signing.loads(token, salt=SALT, max_age=600)
    except (signing.BadSignature, ValueError, TypeError):
        raise Problem(STALE, 409) from None


def _reported_key(job):
    if job.payload.get("_reported_key"):
        return job.payload["_reported_key"]
    # r25 recorded a successful create followed by a unique-key conflict in detail.
    match = re.match(r"Jira 返回的工单号 ([A-Z][A-Z0-9_]*-[0-9]+) 无法关联", job.detail)
    return match.group(1) if match else ""


def _key(data, job):
    key = text_field(data, "jira_key", limit=100, required=True).upper()
    require(re.fullmatch(re.escape(job.payload["project_key"]) + r"-[0-9]+", key),
            "工单号须与原建单系统一致，例如 " + job.payload["project_key"] + "-123")
    reported = _reported_key(job)
    require(not reported or key == reported, "请核对原建单返回的工单号", 409)
    return key


def _available(key):
    for model in (Todo, RemediationJira):
        require(not model.objects.filter(jira_key=key).exists(), "工单已关联其他待办，不能重复关联", 409)


def _check_idle(job):
    # No database locks during a gateway call. Expire the reservation if the web
    # process dies before recording the result (the gateway timeout is 10 s).
    lookup = job.payload.get("_verification_lookup", {})
    require(lookup.get("until", 0) <= time.time(), "正在核对这条请求，请稍后刷新", 409)


def _lookup(user, pk, project_id, data, snapshot):
    with transaction.atomic():
        project, todo, job = _pending(user, pk, project_id, lock=True)
        require(_snapshot(user, project, todo, job) == snapshot, STALE, 409)
        _check_idle(job)
        key = _key(data, job)
        _available(key)
        lookup_id = uuid.uuid4().hex
        job.payload["_verification_lookup"] = {"id": lookup_id, "until": int(time.time()) + 90}
        job.save(update_fields=["payload"])
    issue = None
    try:
        issue = verification_issue(key, todo.link_label.hex, job.payload["title"])
    except JiraError as exc:
        if exc.reason in ("request_mismatch", "key_mismatch"):
            raise Problem(str(exc), 409) from None
        raise Problem("未能核实这张工单，请核对单号或稍后重试。原请求仍待确认。", 502) from None
    finally:
        with transaction.atomic():
            current = JiraJob.objects.select_for_update().get(pk=job.pk)
            require(current.payload.get("_verification_lookup", {}).get("id") == lookup_id, STALE, 409)
            # Keep the latest lookup ID even when the response is invalid. An older
            # successful lookup must not override a newer contradictory result.
            current.payload["_verification_lookup"] = {"id": lookup_id}
            if issue and issue["request_matched"]:
                current.payload["_reported_key"] = key
            current.save(update_fields=["payload"])

    # Recheck visibility after the remote call. A matched creation ID prevents
    # a second create from *any* window, even if a subsequent link is rejected.
    project, todo, job = _pending(user, pk, project_id)
    require(_snapshot(user, project, todo, job) == snapshot, STALE, 409)
    require(job.payload.get("_verification_lookup", {}).get("id") == lookup_id, STALE, 409)
    mismatch = issue.pop("mismatch", "")
    if mismatch or not issue["jira_status"]:
        # A known creation receipt with incomplete details is a decision conflict,
        # not an outage. Keep ordinary upstream failures on the redacted 502 path.
        reported = _reported_key(job)
        require(mismatch or reported, "工单状态无效，请稍后重新核对", 502)
        return {"error": mismatch or "原请求已建单，但工单状态无效，请稍后重新核对",
                "reported_key": reported}, 409
    evidence = {"snapshot": snapshot, "issue": issue, "lookup": lookup_id}
    return {**issue, "token": signing.dumps(evidence, salt=SALT)}


@never_cache
@endpoint("GET POST")
def verification(request, data, pk):
    user = request.user
    permit(manager(user))
    project_id = Todo.objects.values_list("milestone__project_id", flat=True).get(pk=pk, deleted=False)
    if request.method == "GET":
        project, todo, job = _pending(user, pk, project_id)
        return {
            "token": signing.dumps({"snapshot": _snapshot(user, project, todo, job)}, salt=SALT),
            "version": todo.version, "request_id": todo.link_label.hex,
            "system_id": job.payload["project_key"], "original_title": job.payload["title"],
            "original_assignee": job.payload["jira_assignee"], "reported_key": _reported_key(job),
        }

    action = data.get("action")
    require(action in ("lookup", "resubmit", "link"), "核实操作无效")
    fields = {"action", "token"}
    if action != "resubmit":
        fields.add("jira_key")
    if action != "lookup":
        fields.add("confirmed")
        require(data.get("confirmed") is True, "请先核实原请求并确认操作")
    require(set(data) == fields, "核实参数不完整或含不支持的字段")
    claim = _claim(data)
    require(("issue" in claim) == (action == "link"), STALE, 409)
    if action == "lookup":
        return _lookup(user, pk, project_id, data, claim["snapshot"])

    with transaction.atomic():
        project, todo, job = _pending(user, pk, project_id, lock=True)
        require(claim["snapshot"] == _snapshot(user, project, todo, job), STALE, 409)
        _check_idle(job)
        latest = job.payload.pop("_verification_lookup", {})
        if action == "resubmit":
            require(not _reported_key(job), "原请求已返回工单号，不能重新建单", 409)
            require(create_url_configured(), "请先检查生产 Jira 建单配置", 409)
            project_assignee(job.payload["jira_assignee"], project, user)
            # Reuse the exact original job, fields and gateway X-Request-ID.
            # The trace of the new web operation is separate from the gateway ID.
            if request_id.get():
                job.payload["_request_id"] = request_id.get()
            job.state, todo.sync_state = "queued", "queued"
        else:
            require(latest.get("id") and claim.get("lookup") == latest["id"], STALE, 409)
            issue = claim["issue"]
            key = _key(data, job)
            require(issue["jira_key"] == key, STALE, 409)
            todo.jira_key = key
            todo.jira_status = issue["jira_status"]
            todo.jira_assignee_name = issue["jira_assignee_name"]
            todo.jira_assignee_account = ""
            job.state, todo.sync_state = "done", "synced"
        job.claim, job.detail, job.verify_only = None, "", False
        job.save()
        todo.sync_error = ""
        todo.version += 1
        fields = ["version", "sync_state", "sync_error"]
        if action == "link":
            fields.extend(["jira_key", "jira_status", "jira_assignee_name", "jira_assignee_account"])
            try:
                save_todo_jira_fields(todo, fields)
            except IntegrityError as exc:
                raise Problem("工单已关联其他待办，不能重复关联", 409) from exc
        else:
            todo.save(update_fields=fields)
        audit(user, "jira_verify", todo,
              before={"sync_state": "uncertain", "job_id": job.pk, "request_id": todo.link_label.hex},
              after={"resolution": action, "project_id": project.pk, "sync_state": todo.sync_state,
                     "jira_key": todo.jira_key, "title": job.payload["title"],
                     **({"request_matched": issue["request_matched"], "title_matched": bool(issue["title"])}
                        if action == "link" else {})})
    return {"state": todo.sync_state, "jira_key": todo.jira_key}, 202 if action == "resubmit" else 200
