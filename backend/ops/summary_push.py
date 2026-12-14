"""Project summary reminders delivered to the OPS enterprise WeChat robot gateway."""
from datetime import datetime, time, timedelta
from http.client import HTTPException
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .http import (
    audit, boolean, choice, endpoint, integer, manager, mobile_field, permit, positive_query_int, require,
    save_change, stamp, text_field, version,
)
from .jira_client import NoRedirect
from .models import (
    Person, Project, ProjectEvent, ProjectSummary, RemediationTask, SummaryPushRule, SummaryPushRun, Todo,
)


DEFAULT_MESSAGE = "请各项目 SRE 填写或更新本期项目总结。"
DEFAULT_OVERDUE_MESSAGE = "以下待办任务已逾期，请及时跟进处理。"
RULE_KINDS = ("summary", "overdue_todo")


def gateway_url():
    url = os.environ.get("OPS_ROBOT_URL", "").strip()
    try:
        parsed = urlsplit(url)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.fragment:
            return url
    except ValueError:
        pass
    return ""


def next_schedule(rule, now):
    if not rule.enabled or rule.deleted:
        return None
    local = timezone.localtime(now)
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        slot = datetime.combine(day, rule.time, tzinfo=local.tzinfo)
        if day.isoweekday() in rule.weekdays and slot > local:
            return slot


def rule_json(rule):
    return {
        "id": rule.pk, "version": rule.version, "name": rule.name, "group_id": rule.group_id,
        "kind": rule.kind, "lookback_days": rule.lookback_days,
        "include_remediation": rule.include_remediation,
        "project_group_ids": list(rule.project_group_ids or []),
        "message": rule.message,
        "enabled": rule.enabled, "weekdays": rule.weekdays, "time": rule.time.strftime("%H:%M"),
        "next_run_at": stamp(rule.next_run_at),
    }


def paginated(rows, params, render):
    page = positive_query_int(params.get("page", "1"), "page")
    size = positive_query_int(params.get("page_size", "15"), "page_size")
    require(size <= 100, "每页最多 100 项")
    total = rows.count()
    page = min(page, max(1, (total + size - 1) // size))
    offset = (page - 1) * size
    return {"items": [render(row) for row in rows[offset:offset + size]], "total": total, "page": page, "page_size": size}


def update_rule(rule, data):
    rule.name = text_field(data, "name", rule.name, limit=80, required=True)
    rule.group_id = text_field(data, "group_id", rule.group_id, limit=100, required=True)
    rule.kind = choice(data, "kind", rule.kind or "summary", RULE_KINDS)
    default_message = DEFAULT_OVERDUE_MESSAGE if rule.kind == "overdue_todo" else DEFAULT_MESSAGE
    rule.message = text_field(data, "message", rule.message or default_message, limit=500, required=True)
    rule.lookback_days = integer(data.get("lookback_days", rule.lookback_days), "lookback_days", maximum=366)
    rule.include_remediation = boolean(
        data.get("include_remediation", rule.include_remediation), "include_remediation"
    )
    raw_group_ids = data.get("project_group_ids", rule.project_group_ids if rule.project_group_ids is not None else [])
    require(isinstance(raw_group_ids, list), "project_group_ids 应为数组")
    rule.project_group_ids = sorted({integer(gid, "project_group_ids") for gid in raw_group_ids})
    rule.enabled = boolean(data.get("enabled", rule.enabled), "enabled")
    default_days = [1, 2, 3, 4, 5] if rule.kind == "overdue_todo" else [5]
    days = data.get("weekdays", rule.weekdays if rule.weekdays is not None else default_days)
    require(isinstance(days, list) and days, "请选择推送星期")
    rule.weekdays = sorted({integer(day, "weekdays", maximum=7) for day in days})
    default_time = "09:30" if rule.kind == "overdue_todo" else "16:00"
    raw = data.get("time", rule.time.strftime("%H:%M") if rule.time else default_time)
    require(isinstance(raw, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", raw), "请填写有效的 HH:mm 时间")
    rule.time = time.fromisoformat(raw)


@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def rules(request, data, pk=None):
    permit(manager(request.user))
    require((pk is None) == (request.method in ("GET", "POST")), "无效路径", 405)
    rows = SummaryPushRule.objects.filter(deleted=False)
    if request.method == "GET":
        return {**paginated(rows.order_by("-pk"), request.GET, rule_json), "gateway_configured": bool(gateway_url())}
    rule = rows.select_for_update().get(pk=pk) if pk is not None else SummaryPushRule()
    before = rule_json(rule) if pk is not None else None
    if pk is not None:
        version(rule, data)
    if request.method == "DELETE":
        rule.enabled = False
        rule.deleted = True
        rule.next_run_at = None
        save_change(rule)
        audit(request.user, "delete", rule, before=before)
        return None, 204
    update_rule(rule, data)
    if before is None or any(before[k] != rule_json(rule)[k] for k in ("enabled", "weekdays", "time")):
        rule.next_run_at = next_schedule(rule, timezone.now())
    if before is None:
        rule.save()
    else:
        save_change(rule)
    after = rule_json(rule)
    audit(request.user, "update" if before else "create", rule, before=before, after=after)
    return after, 200 if before else 201


def overdue_targets(rule, day, *, lock=False):
    group_ids = list(rule.project_group_ids or [])
    items = []
    project_map = {}

    todo_qs = (
        Todo.objects.filter(
            deleted=False,
            milestone__deleted=False,
            milestone__project__deleted_at__isnull=True,
            milestone__project__archived_at__isnull=True,
            end_date__lt=day,
            assignee__is_active=True,
        )
        .exclude(status="done")
        .exclude(assignee__role="pending")
        .filter(Q(milestone__project__group__isnull=True) | ~Q(milestone__project__group__kind="events"))
        .select_related("assignee", "milestone__project__reporter")
        .order_by("end_date", "pk")
    )
    if group_ids:
        todo_qs = todo_qs.filter(milestone__project__group_id__in=group_ids)

    for todo in todo_qs:
        project = todo.milestone.project
        person = todo.assignee
        overdue_days = (day - todo.end_date).days
        project_map[project.pk] = project
        items.append({
            "id": todo.pk,
            "task_type": "todo",
            "title": todo.title,
            "project_id": project.pk,
            "project_name": project.name,
            "assignee": person.username,
            "assignee_name": person.first_name or person.username,
            "due_date": todo.end_date.isoformat(),
            "overdue_days": overdue_days,
            "_person": person,
        })

    if rule.include_remediation:
        event_projects = Project.objects.filter(archived_at__isnull=True, group__kind="events")
        if group_ids:
            event_projects = event_projects.filter(group_id__in=group_ids)
        links = (
            ProjectEvent.objects.filter(project__in=event_projects)
            .select_related("project__reporter")
            .order_by("project_id", "pk")
        )
        manual_projects = {}
        incident_projects = {}
        for link in links:
            if link.incident_id:
                incident_projects.setdefault(link.incident_id, link.project)
            else:
                manual_projects.setdefault(link.pk, link.project)
        if manual_projects or incident_projects:
            rem_filter = Q()
            if manual_projects:
                rem_filter |= Q(remediation__manual_event_id__in=manual_projects.keys())
            if incident_projects:
                rem_filter |= Q(remediation__incident_id__in=incident_projects.keys())
            rem_qs = (
                RemediationTask.objects.filter(
                    done=False,
                    due_date__lt=day,
                    assignee__is_active=True,
                )
                .exclude(assignee__role="pending")
                .filter(rem_filter)
                .select_related("assignee", "remediation")
                .order_by("due_date", "pk")
            )
            seen_rem_ids = set()
            for task in rem_qs:
                if task.pk in seen_rem_ids:
                    continue
                seen_rem_ids.add(task.pk)
                rem = task.remediation
                project = (
                    incident_projects.get(rem.incident_id)
                    if rem.incident_id
                    else manual_projects.get(rem.manual_event_id)
                )
                if not project:
                    continue
                person = task.assignee
                overdue_days = (day - task.due_date).days
                project_map[project.pk] = project
                items.append({
                    "id": task.pk,
                    "task_type": "remediation",
                    "title": task.title,
                    "project_id": project.pk,
                    "project_name": project.name,
                    "assignee": person.username,
                    "assignee_name": person.first_name or person.username,
                    "due_date": task.due_date.isoformat(),
                    "overdue_days": overdue_days,
                    "_person": person,
                })

    items.sort(key=lambda row: (-row["overdue_days"], row["due_date"], row["project_id"], row["task_type"], row["id"]))

    # Two workers may be sending different rules for the same people.
    people = Person.objects.filter(pk__in={row["_person"].pk for row in items}, is_active=True).exclude(
        role="pending"
    ).order_by("pk")
    if lock:
        people = people.select_for_update()
    available = {p.pk: p for p in people if not p.last_overdue_reminder_on or p.last_overdue_reminder_on < day}
    items = [row for row in items if row["_person"].pk in available]
    counts = {}
    recipients_map = {}
    mobiles = set()
    for row in items:
        person = available[row.pop("_person").pk]
        counts[row["project_id"]] = counts.get(row["project_id"], 0) + 1
        username = person.username
        entry = recipients_map.get(username)
        if entry is None:
            entry = {
                "username": username,
                "name": person.first_name or username,
                "role": person.effective_role,
                "has_mobile": bool(person.push_mobile),
                "overdue_count": 0,
                "max_overdue_days": 0,
                "_items": [],
            }
            recipients_map[username] = entry
            if person.push_mobile:
                mobiles.add(person.push_mobile)
        entry["overdue_count"] += 1
        if row["overdue_days"] > entry["max_overdue_days"]:
            entry["max_overdue_days"] = row["overdue_days"]
        entry["_items"].append(row)

    recipients = sorted(
        recipients_map.values(),
        key=lambda r: (-r["overdue_count"], -r["max_overdue_days"], r["username"]),
    )
    missing_mobile_names = [r["name"] for r in recipients if not r["has_mobile"]]

    lines = [rule.message]
    if items:
        lines.append(f"统计日期 {day.isoformat()}，共 {len(items)} 项逾期待办，涉及 {len(recipients)} 人")
        shown_items = 0
        max_detail_lines = 30
        for rec in recipients:
            rec_items = rec.pop("_items")
            suffix = "" if rec["has_mobile"] else "（缺手机号，未 @）"
            lines.append(f"· {rec['name']}{suffix}：{rec['overdue_count']} 项逾期（最长逾期 {rec['max_overdue_days']} 天）")
            for item in rec_items:
                if shown_items >= max_detail_lines:
                    break
                kind_label = "整改" if item["task_type"] == "remediation" else "待办"
                lines.append(
                    f"  - [{kind_label}] {item['project_name']} / {item['title']}"
                    f"（截止 {item['due_date']}，逾期 {item['overdue_days']} 天）"
                )
                shown_items += 1
        if len(items) > shown_items:
            lines.append(f"…其余 {len(items) - shown_items} 项请登录 OPS 会议工具查看")
    else:
        for rec in recipients:
            rec.pop("_items", None)
        lines.append(f"统计日期 {day.isoformat()}，当前没有逾期待办")

    projects = [
        {
            "id": pid,
            "name": project_map[pid].name,
            "reporter": project_map[pid].reporter.username,
            "overdue_count": count,
        }
        for pid, count in sorted(counts.items())
    ]
    earliest = min((item["due_date"] for item in items), default=day.isoformat())
    result = {
        "kind": "overdue_todo",
        "projects": projects,
        "recipients": recipients,
        "overdue_items": items,
        "missing_mobile_names": missing_mobile_names,
        "start_date": earliest,
        "end_date": day.isoformat(),
        "content": "\n".join(lines),
        "group_id": rule.group_id,
        "gateway_configured": bool(gateway_url()),
    }
    return result, sorted(mobiles)


def targets(rule, day, *, lock=False):
    if rule.kind == "overdue_todo":
        return overdue_targets(rule, day, lock=lock)
    start = day - timedelta(days=rule.lookback_days - 1)
    summaries = ProjectSummary.objects.filter(project_id=OuterRef("pk"), start_date__lte=day, end_date__gte=start)
    rows = (Project.objects.filter(archived_at__isnull=True)
            .filter(Q(start_date__lte=day) | Q(start_date__isnull=True))
            .filter(Q(end_date__gte=start) | Q(end_date__isnull=True))
            .annotate(submitted=Exists(summaries)).select_related("reporter")
            .prefetch_related(Prefetch("followers", queryset=Person.objects.filter(role="sre", is_active=True)
                                       .order_by("username"), to_attr="sre_followers")))
    projects = []
    recipients = {}
    mobiles = set()
    lines = []
    for project in rows.order_by("pk"):
        sres = {person.username: person for person in [project.reporter, *project.sre_followers]
                if person.is_active and person.effective_role == "sre"}
        if not sres:
            continue
        for username, person in sres.items():
            recipients[username] = {"username": username, "name": person.first_name or username,
                                    "has_mobile": bool(person.push_mobile)}
            if person.push_mobile:
                mobiles.add(person.push_mobile)
        projects.append({"id": project.pk, "name": project.name, "reporter": project.reporter.username,
                         "submitted": project.submitted, "sres": list(sres)})
        names = "、".join(recipients[u]["name"] for u in sres)
        state = "已填" if project.submitted else "待填"
        lines.append(f"· {project.name}（{names}，总结{state}）")
    result = {
        "kind": "summary",
        "projects": projects, "recipients": list(recipients.values()), "start_date": start.isoformat(),
        "end_date": day.isoformat(), "content": "\n".join([rule.message, f"总结周期 {start} 至 {day}", *lines]),
        "group_id": rule.group_id, "gateway_configured": bool(gateway_url()),
    }
    return result, sorted(mobiles)


def preview_key(target, mobiles):
    # Include the actual destinations without exposing phone numbers in the preview.
    payload = json.dumps([target, mobiles], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return salted_hmac("summary-push-preview", payload, algorithm="sha256").hexdigest()


@endpoint("GET")
@transaction.atomic
def preview(request, data, pk):
    permit(manager(request.user))
    rule = SummaryPushRule.objects.get(pk=pk, deleted=False)
    result, mobiles = targets(rule, timezone.localdate())
    return {**result, "preview_key": preview_key(result, mobiles)}


def send_text(url, robot_id, text, mobiles: list[str]):
    payload = {"data": text, "msgtype": "text", "robotId": robot_id, "mobileList": mobiles}
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                  headers={"Content-Type": "application/json", "Connection": "close"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=20) as response:
        raw = response.read(65537)
        if not 200 <= response.status < 300 or len(raw) > 65536:
            return False
        body = json.loads(raw)
    if not isinstance(body, dict) or body.get("code") != "0000":
        return False
    data = body.get("data")
    receipt = data.get("sendRet") if isinstance(data, dict) else None
    return isinstance(receipt, dict) and receipt.get("retCode") == "0000"


def run_json(run):
    return {
        "id": run.pk, "rule_id": run.rule_id, "rule_name": run.rule_name, "source": run.source,
        "operator": run.operator, "group_id": run.group_id, "status": run.status, "detail": run.detail,
        "project_count": run.project_count, "recipient_count": run.recipient_count,
        "created_at": stamp(run.created_at), "finished_at": stamp(run.finished_at),
    }


def deliver(pk, *, now, operator="", request_key=None, requested_version=None, expected_preview=None):
    manual = request_key is not None
    with transaction.atomic():
        rule = SummaryPushRule.objects.select_for_update().filter(pk=pk, deleted=False).first()
        if manual:
            require(rule is not None, "提醒规则已删除", 404)
            existing = SummaryPushRun.objects.filter(rule=rule, dispatch_key=request_key).first()
            if existing:
                return existing
            version(rule, {"version": requested_version})
        else:
            if not rule or not rule.enabled or rule.next_run_at is None or rule.next_run_at > now:
                return
            day = timezone.localdate(now)
            # A stopped worker may have missed several days. Only today's due slot can send.
            due_today = day.isoweekday() in rule.weekdays and rule.time <= timezone.localtime(now).time()
            rule.next_run_at = next_schedule(rule, now)
            rule.save(update_fields=["next_run_at"])
            if not due_today:
                return
            request_key = f"scheduled:{day.isoformat()}:{rule.time:%H:%M}"
            if SummaryPushRun.objects.filter(rule=rule, dispatch_key=request_key).exists():
                return
        day = timezone.localdate(now)
        target, mobiles = targets(rule, day, lock=True)
        if manual and expected_preview is not None:
            require(isinstance(expected_preview, str) and constant_time_compare(
                expected_preview, preview_key(target, mobiles)
            ), "推送内容或联系人已变化，请重新预览后发送", 409)
        status, detail = "sending", "正在等待网关回执"
        url = gateway_url()
        is_overdue = rule.kind == "overdue_todo"
        missing = (
            target.get("missing_mobile_names", [])
            if is_overdue
            else [row["name"] for row in target["recipients"] if not row["has_mobile"]]
        )
        if is_overdue:
            if not target.get("overdue_items"):
                status, detail = "skipped", "当前没有需要提醒的逾期待办"
            elif not mobiles:
                status = "failed"
                detail = f"{len(missing)} 名待办跟进人缺少手机号，请在「提醒联系人」中补录：" + "、".join(missing[:3])[:120]
            elif not url:
                status, detail = "failed", "请在 app.env 配置有效的 OPS_ROBOT_URL 并重启服务"
        else:
            if not target["projects"]:
                status, detail = "skipped", "本期项目没有需要提醒的 SRE"
            elif missing:
                status = "failed"
                detail = f"{len(missing)} 名 SRE 缺少手机号，请在「提醒联系人」中补录：" + "、".join(missing[:3])[:120]
            elif not url:
                status, detail = "failed", "请在 app.env 配置有效的 OPS_ROBOT_URL 并重启服务"
        recipient_count = len(target["recipients"])
        if is_overdue:
            notified = [r["username"] for r in target["recipients"] if r["has_mobile"]]
            recipient_count = len(notified) if status == "sending" else 0
            if recipient_count:
                # Reserve before handing off. A timeout cannot prove that the gateway did not send.
                Person.objects.filter(username__in=notified).update(last_overdue_reminder_on=day)
        run = SummaryPushRun.objects.create(rule=rule, dispatch_key=request_key, rule_name=rule.name,
            group_id=rule.group_id, source="manual" if manual else "scheduled", operator=operator,
            status=status, detail=detail, finished_at=None if status == "sending" else now,
            project_count=len(target["projects"]), recipient_count=recipient_count)
    if status != "sending":
        return run
    try:
        sent = send_text(url, run.group_id, target["content"], mobiles)
    except (HTTPException, OSError, ValueError):
        sent = False
    run.status = "sent" if sent else "unknown"
    if sent:
        if is_overdue and missing:
            names = "、".join(missing[:3]) + ("等" if len(missing) > 3 else "")
            run.detail = f"企微网关已确认接收（另有 {len(missing)} 人缺手机号未 @：{names}）"[:200]
        else:
            run.detail = "企微网关已确认接收"
    else:
        run.detail = "网关回执未确认，请核对群消息"
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "detail", "finished_at"])
    return run


@endpoint("POST")
def send(request, data, pk):
    permit(manager(request.user))
    try:
        request_key = "manual:" + UUID(str(data.get("request_id"))).hex
    except ValueError:
        require(False, "request_id 应为 UUID")
    return run_json(deliver(pk, now=timezone.now(), operator=request.user.username,
                            request_key=request_key, requested_version=data.get("version"),
                            expected_preview=data.get("preview_key")))


@endpoint("GET")
def runs(request, data):
    permit(manager(request.user))
    return paginated(SummaryPushRun.objects.order_by("-pk"), request.GET, run_json)


def contact_json(user, *, include_role=False):
    row = {"username": user.username, "name": user.first_name or user.username, "mobile": user.push_mobile}
    if include_role:
        row["role"] = user.effective_role
    return row


@endpoint("GET PUT")
@transaction.atomic
def contacts(request, data, username=None):
    permit(manager(request.user))
    require((username is None) == (request.method == "GET"), "无效路径", 405)
    if request.method == "GET":
        scope = request.GET.get("scope", "").strip()
        require(scope in ("", "sre", "all"), "scope 取值无效")
        if scope == "all":
            users = Person.objects.filter(is_active=True, role__in=("sre", "member"))
        else:
            users = Person.objects.filter(is_active=True, role="sre")
        search = request.GET.get("search", "").strip()
        if search:
            users = users.filter(Q(username__icontains=search) | Q(first_name__icontains=search))
        include_role = scope in ("all", "sre")
        return paginated(users.order_by("username"), request.GET, lambda u: contact_json(u, include_role=include_role))
    users = Person.objects.filter(is_active=True, role__in=("sre", "member"))
    user = users.select_for_update().get(username=username)
    require(user.push_mobile == data.get("previous_mobile"), "手机号已变更，请刷新后重试", 409)
    require("mobile" in data, "请填写手机号或空字符串")
    mobile = mobile_field(data)
    if user.push_mobile == mobile:
        return contact_json(user, include_role=True)
    user.push_mobile = mobile
    user.save(update_fields=["push_mobile"])
    audit(request.user, "push_contact", user, after={
        "id": user.username, "name": user.first_name or user.username, "configured": bool(mobile),
    })
    return contact_json(user, include_role=True)


def process_due_rules():
    now = timezone.now()
    # A crash after dispatch has no reliable delivery evidence. Never retry that slot automatically.
    SummaryPushRun.objects.filter(status="sending", created_at__lt=now - timedelta(minutes=10)).update(
        status="unknown", detail="推送进程未记录最终回执，请核对群消息", finished_at=now)
    due = SummaryPushRule.objects.filter(deleted=False, enabled=True, next_run_at__lte=now).order_by("next_run_at", "pk")
    for pk in list(due.values_list("pk", flat=True)[:50]):
        deliver(pk, now=timezone.now())
