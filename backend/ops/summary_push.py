"""Project summaries and daily task reminders sent through the OPS robot gateway."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from http.client import HTTPException
import json
import os
import re
from typing import NamedTuple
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
    Person, Project, ProjectEvent, ProjectSummary, RemediationTask, RuntimeStatus, SummaryPushRule, SummaryPushRun, Todo,
)


DEFAULT_MESSAGES = {
    "summary": "请各项目负责人填写或更新本期项目总结。",
    "overdue_todo": "以下待办任务已逾期，请及时跟进处理。",
    "due_soon_todo": "以下待办将在今天或未来三天内到期，请及时跟进处理。",
}
TASK_KINDS = ("overdue_todo", "due_soon_todo")
DUE_SOON = timedelta(days=3)
MAX_WECOM_BYTES = 2000
MAX_REMINDER_ITEMS = 30


def _quota_key(day):
    return f"push_quota:{day.isoformat()}"


def _sent_quota_keys(day):
    row = RuntimeStatus.objects.filter(key=_quota_key(day)).first()
    sent = (row.counts or {}).get("sent") if row and isinstance(row.counts, dict) else None
    return set(sent) if isinstance(sent, list) else set(sent.keys()) if isinstance(sent, dict) else set()


def _record_sent_quota(day, notified_pairs):
    if not notified_pairs:
        return
    now = timezone.now()
    key = _quota_key(day)
    with transaction.atomic():
        row, created = RuntimeStatus.objects.select_for_update().get_or_create(
            key=key, defaults={"last_run_at": now, "last_success_at": now, "result": "success", "counts": {"sent": []}},
        )
        sent = set((row.counts or {}).get("sent", []))
        sent.update(f"{rid}:{pid}" for rid, pid in notified_pairs)
        row.counts = {"sent": sorted(sent)}
        row.last_run_at = now
        row.last_success_at = now
        row.result = "success"
        row.save(update_fields=["counts", "last_run_at", "last_success_at", "result"])
        Person.objects.filter(pk__in={pid for _, pid in notified_pairs}).update(last_overdue_reminder_on=day)


class ReminderTask(NamedTuple):
    title: str
    due: date
    assignee_id: int
    project_id: int
    kind: str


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


def scheduled_tasks():
    return SummaryPushRule.objects.filter(deleted=False, enabled=True, kind__in=TASK_KINDS).order_by("pk")


def rule_warnings(rule, scheduled):
    if not rule.enabled or rule.kind not in TASK_KINDS:
        return []
    warnings = []
    weekdays = set(rule.weekdays)
    peers = [other for other in scheduled if other.pk != rule.pk and weekdays.intersection(other.weekdays)]
    same = [other.name for other in peers if other.group_id == rule.group_id]
    if same:
        names = "、".join(same[:2]) + ("等" if len(same) > 2 else "")
        warnings.append(f"与「{names}」同日推送到同一机器人，重复成员的事项会合并至首次提醒。")
    return warnings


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
    rule.kind = choice(data, "kind", rule.kind or "summary", tuple(DEFAULT_MESSAGES))
    rule.message = text_field(data, "message", rule.message or DEFAULT_MESSAGES[rule.kind], limit=500, required=True)
    rule.lookback_days = integer(data.get("lookback_days", rule.lookback_days), "lookback_days", maximum=366)
    rule.include_remediation = boolean(
        data.get("include_remediation", rule.include_remediation), "include_remediation"
    )
    raw_group_ids = data.get("project_group_ids", rule.project_group_ids if rule.project_group_ids is not None else [])
    require(isinstance(raw_group_ids, list), "project_group_ids 应为数组")
    rule.project_group_ids = sorted({integer(gid, "project_group_ids") for gid in raw_group_ids})
    rule.enabled = boolean(data.get("enabled", rule.enabled), "enabled")
    default_days = [1, 2, 3, 4, 5] if rule.kind in TASK_KINDS else [5]
    days = data.get("weekdays", rule.weekdays if rule.weekdays is not None else default_days)
    require(isinstance(days, list) and days, "请选择推送星期")
    rule.weekdays = sorted({integer(day, "weekdays", maximum=7) for day in days})
    default_time = "09:30" if rule.kind in TASK_KINDS else "16:00"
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
        scheduled = list(scheduled_tasks().only("name", "group_id", "weekdays"))
        page = paginated(rows.order_by("-pk"), request.GET,
                         lambda rule: {**rule_json(rule), "warnings": rule_warnings(rule, scheduled)})
        return {**page, "gateway_configured": bool(gateway_url())}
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
    return {**after, "warnings": rule_warnings(rule, scheduled_tasks())}, 200 if before else 201


def matching_projects(rules):
    projects = Project.objects.filter(archived_at__isnull=True).exclude(status__in=("paused", "completed"))
    if all(r.project_group_ids for r in rules):
        groups = {gid for r in rules for gid in r.project_group_ids}
        projects = projects.filter(group_id__in=groups)
    return projects


def task_rows(rules, day, assignees=None):
    """Read each date range once, regardless of the number of overlapping rules."""
    for kind in TASK_KINDS:
        scoped = [rule for rule in rules if rule.kind == kind]
        if not scoped:
            continue
        overdue = kind == "overdue_todo"
        ordinary = Todo.objects.filter(
            deleted=False, milestone__deleted=False,
            milestone__project__in=matching_projects(scoped).exclude(group__kind="events"),
        ).exclude(status="done")
        if assignees is not None:
            ordinary = ordinary.filter(assignee_id__in=assignees)
        if overdue:
            ordinary = ordinary.filter(end_date__lt=day)
        else:
            ordinary = ordinary.filter(end_date__range=(day, day + DUE_SOON))
        columns = ("pk", "title", "end_date", "assignee_id", "milestone__project_id")
        for pk, title, due, person, project in ordinary.values_list(*columns):
            yield ("todo", pk), ReminderTask(title, due, person, project, "todo")

        # A group's ordinary tasks do not imply permission to include its event tasks.
        with_fixes = [rule for rule in scoped if rule.include_remediation]
        if not with_fixes:
            continue
        tasks = RemediationTask.objects.filter(done=False)
        if assignees is not None:
            tasks = tasks.filter(assignee_id__in=assignees)
        tasks = tasks.filter(due_date__lt=day) if overdue else tasks.filter(due_date__range=(day, day + DUE_SOON))
        events = ProjectEvent.objects.filter(project__in=matching_projects(with_fixes).filter(group__kind="events"))
        # Only load matching links. A shared incident appears once under the first eligible project.
        related = tasks.order_by()
        events = events.filter(
            Q(incident_id__in=related.values("remediation__incident_id"))
            | Q(pk__in=related.values("remediation__manual_event_id"))
        ).order_by("project_id", "pk")
        incidents, manual = {}, {}
        for incident, event, project in events.values_list("incident_id", "pk", "project_id"):
            if incident:
                incidents.setdefault(incident, project)
            else:
                manual[event] = project
        if not incidents and not manual:
            continue
        tasks = tasks.filter(Q(remediation__incident_id__in=incidents.keys())
                             | Q(remediation__manual_event_id__in=manual.keys()))
        columns = ("pk", "title", "due_date", "assignee_id", "plan",
                   "remediation__incident_id", "remediation__manual_event_id")
        for pk, title, due, person, plan, incident, event in tasks.values_list(*columns):
            project = incidents[incident] if incident else manual[event]
            yield ("remediation", pk), ReminderTask(title, due, person, project, plan)


def _push_content(lines):
    # Keep the statistics, names and omission notices intact. The first line is
    # the configurable message, whose 500 characters alone can use 2,000 bytes.
    message = lines[0].encode("utf-8")
    details = "\n".join(lines[1:])
    available = MAX_WECOM_BYTES - len(details.encode("utf-8"))
    if available < 0:
        raise ValueError("提醒明细超过字节预算")
    if len(message) + 1 <= available:
        return lines[0] + "\n" + details
    marker = "…（正文已截短）\n"
    prefix_bytes = available - len(marker.encode("utf-8"))
    if prefix_bytes < 0:
        return details
    return message[:prefix_bytes].decode("utf-8", errors="ignore") + marker + details


def reminder_content(rule, day, recipients, by_owner):
    header = [rule.message]
    total = sum(rec["task_count"] for rec in recipients)
    if not total:
        label = "逾期" if rule.kind == "overdue_todo" else "临期"
        return _push_content([*header, f"统计日期 {day}，当前没有{label}待办"])
    header.append(f"统计日期 {day}，共 {total} 项待办，涉及 {len(recipients)} 人")
    footer = "请登录工作台核对本人全部逾期和临期待办。"
    reserve_tail = f"…本群另有 {total} 项未展开，{len(recipients)} 人未列出"
    budget = MAX_WECOM_BYTES - len("\n".join([*header, reserve_tail, footer]).encode("utf-8"))
    labels = {"todo": "待办", "short": "短期整改", "long": "长期整改"}

    # Keep the first owner even if that requires shortening the custom message.
    owner_lines = []
    used = 0
    for rec in recipients:
        suffix = "" if rec["has_mobile"] else "（缺手机号，未 @）"
        counts = []
        if rec["overdue_count"]:
            counts.append(f"{rec['overdue_count']} 项逾期（最长逾期 {rec['max_overdue_days']} 天）")
        if rec["due_soon_count"]:
            counts.append(f"{rec['due_soon_count']} 项临期")
        owner_line = f"· {rec['name']}{suffix}，{'，'.join(counts)}"
        owner_bytes = len(owner_line.encode("utf-8")) + 1
        if used + owner_bytes > budget and owner_lines:
            break
        owner_lines.append((rec["username"], owner_line))
        used += owner_bytes

    # Step 2: Allocate task detail lines round-robin within BOTH item cap and UTF-8 byte budget.
    chosen_lines = {u: [] for u, _ in owner_lines}
    queues = []
    for username, _ in owner_lines:
        formatted = []
        for item in by_owner[username]:
            when = "今天到期"
            if item["overdue_days"]:
                when = f"逾期 {item['overdue_days']} 天"
            elif item["days_left"]:
                when = f"剩余 {item['days_left']} 天"
            formatted.append(
                f"  - [{labels[item['kind']]}] {item['project_name']} / {item['title']}"
                f"（截止 {item['due_date']}，{when}）"
            )
        if formatted:
            queues.append((username, formatted))

    shown = 0
    while queues and shown < MAX_REMINDER_ITEMS:
        next_queues = []
        progressed = False
        for username, items in queues:
            if shown >= MAX_REMINDER_ITEMS:
                break
            line = items[0]
            line_bytes = len(line.encode("utf-8")) + 1
            if used + line_bytes <= budget:
                chosen_lines[username].append(line)
                used += line_bytes
                shown += 1
                progressed = True
                if len(items) > 1:
                    next_queues.append((username, items[1:]))
        if not progressed:
            break
        queues = next_queues

    lines = list(header)
    for username, owner_line in owner_lines:
        lines.append(owner_line)
        lines.extend(chosen_lines[username])
    if total > shown:
        omitted = len(recipients) - len(owner_lines)
        notice = f"…本群另有 {total - shown} 项未展开"
        lines.append(f"{notice}，{omitted} 人未列出" if omitted else notice)
    lines.append(footer)
    return _push_content(lines)


def daily_tasks(rule, day, lock, scheduled):
    tasks = dict(task_rows([rule], day))
    people = Person.objects.filter(pk__in={row.assignee_id for row in tasks.values()}, is_active=True).exclude(
        role="pending"
    ).order_by("pk")
    if lock:
        people = people.select_for_update()
    # A successful sender records quota before it clears "sending". Read in
    # reverse order so a concurrent receipt cannot slip between both checks.
    in_flight = SummaryPushRun.objects.filter(
        group_id=rule.group_id, status="sending",
        created_at__gte=timezone.now() - timedelta(minutes=10),
    ).exists()
    sent_keys = _sent_quota_keys(day)
    available = {}
    for p in people:
        if in_flight:
            continue
        if f"{rule.pk}:{p.pk}" in sent_keys:
            continue
        available[p.pk] = p
    warnings = []
    skipped = len(people) - len(available)
    if skipped:
        warnings.append(
            "同机器人已有推送正在等待回执，已跳过重复发送。" if in_flight
            else f"{skipped} 人今日已在该规则（或同群合并规则）确认提醒，已按成员去重。"
        )
    tasks = {key: row for key, row in tasks.items() if row.assignee_id in available}
    notified_pairs = {(rule.pk, p.pk) for p in available.values() if p.push_mobile}
    if not available:
        return tasks, available, warnings, notified_pairs
    if scheduled is None:
        scheduled = scheduled_tasks()
    peers = [r for r in scheduled if r.enabled and r.pk != rule.pk and day.isoweekday() in r.weekdays]
    same_robot = [r for r in peers if r.group_id == rule.group_id]
    previous = len(tasks)
    matched = False
    for peer in same_robot:
        eligible = [pid for pid in available if f"{peer.pk}:{pid}" not in sent_keys]
        for key, row in task_rows([peer], day, eligible):
            matched = True
            tasks.setdefault(key, row)
            if available[row.assignee_id].push_mobile:
                notified_pairs.add((peer.pk, row.assignee_id))
    if len(tasks) > previous:
        warnings.append(f"同一机器人有重叠成员，已合并其他规则的 {len(tasks) - previous} 项待办。")
    elif matched:
        warnings.append("同一机器人有重复待办，已合并提醒。")
    return tasks, available, warnings, notified_pairs


def task_targets(rule, day, *, lock=False, scheduled=None):
    tasks, available, warnings, notified_pairs = daily_tasks(rule, day, lock, scheduled)
    project_rows = Project.objects.filter(pk__in={row.project_id for row in tasks.values()}).order_by("pk")
    projects = {
        pk: {"id": pk, "name": name, "reporter": reporter, "overdue_count": 0, "due_soon_count": 0, "task_count": 0}
        for pk, name, reporter in project_rows.values_list("pk", "name", "reporter__username")
    }
    items = []
    for (task_type, pk), (title, due, owner, pid, kind) in tasks.items():
        person = available[owner]
        items.append({
            "id": pk, "task_type": task_type, "kind": kind, "title": title,
            "project_id": pid, "project_name": projects[pid]["name"],
            "assignee": person.username, "assignee_name": person.first_name or person.username,
            "due_date": due.isoformat(), "overdue_days": max(0, (day - due).days), "days_left": (due - day).days,
        })
    items.sort(key=lambda row: (row["due_date"], row["project_id"], row["task_type"], row["id"]))
    by_owner = defaultdict(list)
    for item in items:
        project = projects[item["project_id"]]
        project["task_count"] += 1
        project["overdue_count" if item["overdue_days"] else "due_soon_count"] += 1
        by_owner[item["assignee"]].append(item)
    recipients = []
    for person in available.values():
        owned = by_owner[person.username]
        overdue_count = sum(item["days_left"] < 0 for item in owned)
        recipients.append({
            "username": person.username, "name": person.first_name or person.username,
            "role": person.effective_role, "has_mobile": bool(person.push_mobile), "task_count": len(owned),
            "overdue_count": overdue_count, "due_soon_count": len(owned) - overdue_count,
            "max_overdue_days": owned[0]["overdue_days"],
        })
    recipients.sort(key=lambda r: (-r["overdue_count"], -r["max_overdue_days"], -r["task_count"], r["username"]))
    overdue = [item for item in items if item["days_left"] < 0]
    due_soon = [item for item in items if item["days_left"] >= 0]
    result = {
        "kind": rule.kind, "projects": list(projects.values()), "recipients": recipients,
        "task_items": items, "overdue_items": overdue, "due_soon_items": due_soon,
        "missing_mobile_names": [r["name"] for r in recipients if not r["has_mobile"]],
        "start_date": overdue[0]["due_date"] if overdue else day.isoformat(),
        "end_date": (day + DUE_SOON if due_soon or rule.kind == "due_soon_todo" else day).isoformat(),
        "content": reminder_content(rule, day, recipients, by_owner), "warnings": warnings,
        "group_id": rule.group_id, "gateway_configured": bool(gateway_url()),
        "_quota_pairs": sorted(notified_pairs),
    }
    return result, sorted({p.push_mobile for p in available.values() if p.push_mobile})


def targets(rule, day, *, lock=False, scheduled=None):
    if rule.kind in TASK_KINDS:
        return task_targets(rule, day, lock=lock, scheduled=scheduled)
    start = day - timedelta(days=rule.lookback_days - 1)
    summaries = ProjectSummary.objects.filter(project_id=OuterRef("pk"), start_date__lte=day, end_date__gte=start)
    rows = (Project.objects.filter(archived_at__isnull=True)
            .filter(Q(start_date__lte=day) | Q(start_date__isnull=True))
            .filter(Q(end_date__gte=start) | Q(end_date__isnull=True))
            .annotate(submitted=Exists(summaries)).select_related("reporter", "group")
            .prefetch_related(Prefetch("followers", queryset=Person.objects.filter(role="sre", is_active=True)
                                       .order_by("username"), to_attr="sre_followers")))
    if rule.project_group_ids:
        rows = rows.filter(group_id__in=rule.project_group_ids)
    projects = []
    recipients = {}
    mobiles = set()
    lines = []
    for project in rows.order_by("pk"):
        is_events = bool(project.group_id and project.group.kind == "events")
        owners = {}
        if project.reporter.is_active and (
            project.reporter.effective_role == "sre"
            or (is_events and project.reporter.effective_role in ("member", "sre"))
        ):
            owners[project.reporter.username] = project.reporter
        for person in project.sre_followers:
            if person.is_active and person.effective_role == "sre":
                owners[person.username] = person
        if not owners:
            continue
        for username, person in owners.items():
            recipients[username] = {"username": username, "name": person.first_name or username,
                                    "has_mobile": bool(person.push_mobile)}
            if person.push_mobile:
                mobiles.add(person.push_mobile)
        projects.append({"id": project.pk, "name": project.name, "reporter": project.reporter.username,
                         "submitted": project.submitted, "sres": list(owners)})
        names = "、".join(recipients[u]["name"] for u in owners)
        state = "已填" if project.submitted else "待填"
        lines.append(f"· {project.name}（{names}，总结{state}）")
    content_lines = [rule.message, f"总结周期 {start} 至 {day}"]
    used = sum(len(line.encode("utf-8")) + 1 for line in content_lines)
    omitted = "…另有 {} 个项目，请登录系统查看。"
    reserve = max(48, len(omitted.format(len(lines)).encode("utf-8")))
    shown = 0
    for line in lines:
        b = len(line.encode("utf-8")) + 1
        if used + b > MAX_WECOM_BYTES - reserve:
            break
        content_lines.append(line)
        used += b
        shown += 1
    if len(lines) > shown:
        content_lines.append(omitted.format(len(lines) - shown))
    result = {
        "kind": "summary", "warnings": [],
        "projects": projects, "recipients": list(recipients.values()), "start_date": start.isoformat(),
        "end_date": day.isoformat(), "content": _push_content(content_lines),
        "missing_mobile_names": [r["name"] for r in recipients.values() if not r["has_mobile"]],
        "group_id": rule.group_id, "gateway_configured": bool(gateway_url()),
    }
    return result, sorted(mobiles)


def preview_key(target, mobiles):
    # Include the actual destinations without exposing phone numbers in the preview.
    clean = {k: v for k, v in target.items() if not k.startswith("_")}
    payload = json.dumps([clean, mobiles], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return salted_hmac("summary-push-preview", payload, algorithm="sha256").hexdigest()


@endpoint("GET")
@transaction.atomic
def preview(request, data, pk):
    permit(manager(request.user))
    rule = SummaryPushRule.objects.get(pk=pk, deleted=False)
    result, mobiles = targets(rule, timezone.localdate())
    public = {k: v for k, v in result.items() if not k.startswith("_")}
    return {**public, "preview_key": preview_key(public, mobiles)}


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
        # Manual dispatch can target disabled rules too. Lock in the same order
        # until the reservation commits, but merge only enabled peers.
        task_scope = Q(kind__in=TASK_KINDS)
        if not manual:
            task_scope &= Q(enabled=True)
        rules = SummaryPushRule.objects.select_for_update().filter(
            Q(pk=pk) | task_scope, deleted=False,
        ).order_by("pk")
        rule = next((row for row in rules if row.pk == pk), None)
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
        target, mobiles = targets(rule, day, lock=True, scheduled=rules)
        if manual and expected_preview is not None:
            require(isinstance(expected_preview, str) and constant_time_compare(
                expected_preview, preview_key(target, mobiles)
            ), "推送内容或联系人已变化，请重新预览后发送", 409)
        status, detail = "sending", "正在等待网关回执"
        url = gateway_url()
        is_task = rule.kind in TASK_KINDS
        missing = (
            target.get("missing_mobile_names", [])
            if is_task
            else [row["name"] for row in target["recipients"] if not row["has_mobile"]]
        )
        if is_task:
            if not target["task_items"]:
                label = "逾期" if rule.kind == "overdue_todo" else "临期"
                status, detail = "skipped", f"当前没有需要提醒的{label}待办"
                if target["warnings"]:
                    detail = target["warnings"][0]
            elif not mobiles:
                status = "failed"
                detail = f"{len(missing)} 名待办跟进人缺少手机号，请在「提醒联系人」中补录：" + "、".join(missing[:3])[:120]
            elif not url:
                status, detail = "failed", "请在 app.env 配置有效的 OPS_ROBOT_URL 并重启服务"
        else:
            if not target["projects"]:
                status, detail = "skipped", "本期项目没有需要提醒的负责人"
            elif not mobiles:
                status = "failed"
                detail = f"{len(missing)} 名负责人缺少手机号，请在「提醒联系人」中补录：" + "、".join(missing[:3])[:120]
            elif not url:
                status, detail = "failed", "请在 app.env 配置有效的 OPS_ROBOT_URL 并重启服务"
        notified = [r["username"] for r in target["recipients"] if r["has_mobile"]]
        recipient_count = len(notified) if status == "sending" else 0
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
        if is_task:
            _record_sent_quota(day, target["_quota_pairs"])
        if missing:
            names = "、".join(missing[:3]) + ("等" if len(missing) > 3 else "")
            run.detail = f"企微网关已确认接收（另有 {len(missing)} 人缺手机号未 @：{names}）"[:200]
        else:
            run.detail = "企微网关已确认接收"
    else:
        run.detail = "网关回执未确认，请核对群消息（本次未计入已提醒名额，可核对后重发）"
    if target["warnings"]:
        run.detail = (run.detail + "。" + "".join(target["warnings"]))[:200]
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
        if request.GET.get("missing") == "1":
            users = users.filter(push_mobile="")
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
    cutoff_key = _quota_key(timezone.localdate(now) - timedelta(days=7))
    RuntimeStatus.objects.filter(key__startswith="push_quota:", key__lt=cutoff_key).delete()
    due = SummaryPushRule.objects.filter(deleted=False, enabled=True, next_run_at__lte=now).order_by("next_run_at", "pk")
    for pk in list(due.values_list("pk", flat=True)[:50]):
        deliver(pk, now=timezone.now())
