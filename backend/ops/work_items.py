"""One read model for ordinary tasks and the two kinds of remediation."""

from collections import defaultdict
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .excel_output import workbook_response
from .http import choice, date_field, endpoint, local_date_bounds, manager, positive_query_int, require, stamp
from .models import WORK_FIELDS, Project, ProjectEvent, RemediationTask, WorkHistory
from .read import todo_json, todos_query
from .remediation import task_view
from .todo_excel import PRIORITIES, STATES
from .work_history import event_key


KIND_LABELS = {"todo": "普通待办", "short_remediation": "短期整改", "long_remediation": "长期整改"}
FILTERS = ("pending", "today", "due_soon", "overdue", "blocked", "jira_error")
ARCHIVED = Q(archived_at__isnull=False) | Q(status__in=("completed", "paused"))


def due_soon(row, today):
    due = row["end_date"]
    return bool(row["status"] != "done" and due and today.isoformat() <= due <= (today + timedelta(days=3)).isoformat())


def matches(row, flag, today):
    if not flag:
        return True
    if flag == "jira_error":
        return row["sync_state"] in ("failed", "uncertain") or row.get("jira_read_failed", False) or bool(
            row["sync_state"] == "synced" and row.get("jira_key") and row.get("sync_error")
        )
    if row["status"] == "done":
        return False
    if flag == "overdue":
        return row["overdue"]
    if flag == "blocked":
        return bool(row["block_reason"])
    if flag == "today":
        return row["end_date"] == today.isoformat()
    if flag == "due_soon":
        return due_soon(row, today)
    return flag == "pending"


def project_scope(user, scope, archived, project_id, project_ids):
    projects = Project.objects.select_related("group")
    # None combines active and archived projects before shared remediations are de-duplicated.
    if archived is not None:
        projects = projects.filter(ARCHIVED) if archived else projects.exclude(ARCHIVED)
    if project_id:
        projects = projects.filter(pk=project_id)
    if project_ids is not None:
        projects = projects.filter(pk__in=project_ids)
    following = set(projects.filter(followers=user).values_list("pk", flat=True))
    if scope == "team":
        projects = projects.filter(Q(reporter_id=user.pk) | Q(pk__in=following))
    return {p.pk: p for p in projects}, following


def date_range(params):
    key = choice(params, "date_by", "", ("", "period", "created", "due", "completed", "unscheduled"))
    start, end = (date_field(params.get(field)) for field in ("date_from", "date_to"))
    if key == "unscheduled":
        require(not start and not end, "未排期筛选无需日期")
    elif key or start or end:
        require((start or end) and (not start or not end or start <= end), "请选择有效的待办起止日期")
        require(date.max not in (start, end), "日期超出支持范围")
        key = key or "period"
    return key, start, end


def dated_todos(tasks, window):
    key, start, end = window
    if key == "unscheduled":
        return tasks.filter(start_date=None, end_date=None)
    if key in ("created", "completed"):
        begin, until = local_date_bounds(start or end, end or start)
        field = key + "_at"
        if start:
            tasks = tasks.filter(**{field + "__gte": begin})
        if end:
            tasks = tasks.filter(**{field + "__lt": until})
        return tasks.filter(status="done") if key == "completed" else tasks
    start, end = start or date(1000, 1, 1), end or date.max
    if key == "period":
        # A single endpoint is a day rather than an infinitely long project.
        return tasks.filter(
            Q(start_date__lte=end, end_date__gte=start)
            | Q(start_date=None, end_date__range=(start, end))
            | Q(end_date=None, start_date__range=(start, end))
        )
    if key == "due":
        return tasks.filter(end_date__range=(start, end))
    return tasks


def scheduled_fix(row, window):
    key, start, end = window
    start, end = start or date(1000, 1, 1), end or date.max
    if key in ("created", "completed"):
        value = row[key + "_at"]
        return bool(value and start <= timezone.localdate(datetime.fromisoformat(value)) <= end)
    left, right = row.get("start_date"), row["end_date"]
    if key == "unscheduled":
        return not (left or right)
    if key == "period":
        if not (left or right):
            return False
        low, high = sorted((left or right, right or left))
        return low <= end.isoformat() and high >= start.isoformat()
    return True


def ordinary_items(user, projects, following, mine, today, stats_only, window, kind, status):
    if kind not in ("all", "todo"):
        return
    tasks = todos_query().filter(milestone__project_id__in=projects, milestone__deleted=False)
    if mine:
        tasks = tasks.filter(assignee=user)
    if status not in ("", "all"):
        tasks = tasks.filter(status=status)
    tasks = dated_todos(tasks, window)
    if stats_only:
        # The dashboard needs counts and dates, never task text, Jira payloads or person objects.
        for pk, pid, mid, status, due, block, sync, login, name, read_failed, needs_verification in tasks.values_list(
            "pk", "milestone__project_id", "milestone_id", "status", "end_date", "block_reason", "sync_state",
            "assignee__username", "assignee__first_name",
            Q(sync_state="synced", jira_key__isnull=False) & ~Q(jira_key="") & ~Q(sync_error=""),
            Q(sync_state="uncertain", jira_gateway=True) & (Q(jira_key__isnull=True) | Q(jira_key="")),
        ).iterator(chunk_size=1000):
            yield {
                "id": pk, "project_ids": [pid], "item_kind": "todo", "milestone_id": mid, "status": status,
                "end_date": stamp(due), "overdue": bool(due and due < today and status != "done"),
                "block_reason": block, "sync_state": sync, "jira_read_failed": read_failed, "assignee": login, "assignee_name": name,
                "needs_jira_verification": needs_verification,
            }
        return
    for task in tasks:
        project = projects[task.milestone.project_id]
        involved = project.pk in following or project.reporter_id == user.pk
        own = task.assignee_id == user.pk
        edit = (user.effective_role == "admin" or user.effective_role == "sre" and involved
                or own and project.pk in following)
        yield {
            **todo_json(task), "item_kind": "todo", "project_name": project.name, "project_ids": [project.pk],
            "project_names": [project.name],
            "milestone_title": task.milestone.title, "event_id": None, "can_edit": edit, "can_toggle": edit,
            "can_create_jira": (involved if manager(user) else own) and not task.jira_key,
        }


def remediation_times(ids):
    """Return only known first-save and completion transitions, never collector timestamps."""
    created, completed = {}, {}
    facts = WorkHistory.objects.filter(kind="fix", record_id__in=ids).order_by("at", "pk")
    for pk, at, data in facts.values_list("record_id", "at", "snapshot").iterator(chunk_size=500):
        if pk not in created:
            created[pk] = None if data.get("baseline") or data.get("creation_unknown") else stamp(at)
        if data.get("done"):
            completed.setdefault(pk, None if data.get("unknown_completion") else stamp(at))
        else:
            completed.pop(pk, None)
    return created, completed


def remediation_items(user, projects, following, mine, today, stats_only, window, kind, status):
    if kind == "todo" or status == "doing":
        return
    event_projects = [p.pk for p in projects.values() if p.group_id and p.group.kind == "events"]
    if not event_projects:
        return
    candidates = ProjectEvent.objects.filter(project_id__in=event_projects).order_by("project_id", "pk")
    tasks = RemediationTask.objects.select_related("assignee", "remediation", "jira")
    if mine:
        tasks = tasks.filter(assignee=user)
    if kind != "all":
        tasks = tasks.filter(plan=kind.split("_")[0])
    if status in ("open", "done"):
        tasks = tasks.filter(done=status == "done")
    key, start, end = window
    if key == "due":
        tasks = tasks.filter(due_date__range=(start or date(1000, 1, 1), end or date.max))
    elif key == "completed":
        tasks = tasks.filter(done=True)
    elif key == "unscheduled":
        tasks = tasks.filter(due_date=None)
    candidates = candidates.filter(
        Q(incident_id__in=tasks.values("remediation__incident_id"))
        | Q(pk__in=tasks.values("remediation__manual_event_id"))
    )
    links = defaultdict(list)
    incidents, manuals = set(), set()
    for event in candidates.select_related("incident").only("project_id", "incident_id", "incident__system", "title"):
        links[event_key(event.incident_id, event.pk)].append(event)
        if event.incident_id:
            incidents.add(event.incident_id)
        else:
            manuals.add(event.pk)
    if not links:
        return
    tasks = list(tasks.filter(Q(remediation__incident_id__in=incidents)
                              | Q(remediation__manual_event_id__in=manuals)))
    need_times = not stats_only or key in ("created", "completed")
    created, completed = remediation_times([task.pk for task in tasks]) if need_times else ({}, {})
    involved = {p.pk for p in projects.values() if p.reporter_id == user.pk or p.pk in following}
    for task in tasks:
        case = task.remediation
        entries = links[event_key(case.incident_id, case.manual_event_id)]
        # A shared case should open through a project where the viewer can actually act.
        event = next((item for item in entries if item.project_id in involved), entries[0])
        project = projects[event.project_id]
        manage = (user.effective_role == "admin" or case.owner_id == user.pk
                  or user.effective_role == "sre" and project.pk in involved)
        row = {
            **task_view(user, task, manage, event),
            "item_kind": task.plan + "_remediation", "milestone_id": None,
            "project_id": project.pk, "project_name": project.name, "project_ids": [e.project_id for e in entries],
            "project_names": [projects[e.project_id].name for e in entries],
            "event_id": event.pk, "event_title": event.title, "description": event.title,
            "status": "done" if task.done else "open", "end_date": stamp(task.due_date),
            "overdue": bool(not task.done and task.due_date and task.due_date < today),
            "can_edit": manage, "created_at": created.get(task.pk), "completed_at": completed.get(task.pk),
        }
        if scheduled_fix(row, window):
            yield row


def items_for(user, scope="mine", archived=False, project_id=None, *, project_ids=None, stats_only=False,
              window=("", None, None), kind="all", status=""):
    projects, following = project_scope(user, scope, archived, project_id, project_ids)
    mine = scope == "mine"
    today = timezone.localdate()
    rows = list(ordinary_items(user, projects, following, mine, today, stats_only, window, kind, status))
    rows.extend(remediation_items(user, projects, following, mine, today, stats_only, window, kind, status))
    if stats_only:
        return rows
    weights = {key: index for index, key in enumerate(PRIORITIES.values())}
    rows.sort(key=lambda r: (weights.get(r["priority"], 4), r["end_date"] or "9999-12-31", r["item_kind"], r["id"]))
    return rows


def filtered_items(user, params):
    scope = choice(params, "scope", "mine", ("mine", "team", "all"))
    archived = choice(params, "archived", "0", ("0", "1")) == "1"
    kind = choice(params, "kind", "all", ("all", *KIND_LABELS))
    status = choice(params, "status", "", ("", "all", *STATES))
    flag = choice(params, "filter", "", ("", *FILTERS))
    project_id = positive_query_int(params["project_id"], "project_id") if params.get("project_id") else None
    assignee = params.get("assignee")
    priority = choice(params, "priority", "", ("", *PRIORITIES.values()))
    others_only = choice(params, "others_only", "0", ("0", "1")) == "1"
    term = params.get("q", "").strip().casefold()
    today = timezone.localdate()
    for row in items_for(user, scope, archived, project_id, window=date_range(params), kind=kind, status=status):
        if assignee and row["assignee"] != assignee:
            continue
        if priority and row["priority"] != priority:
            continue
        if scope == "team" and others_only and row["assignee"] == user.username:
            continue
        if term:
            keys = ("title", "milestone_title", "description", "assignee", "assignee_name", "jira_key", "system", *WORK_FIELDS)
            candidates = [*row["project_names"], *(row.get(key) for key in keys)]
            if not any(term in (value or "").casefold() for value in candidates):
                continue
        if matches(row, flag, today):
            yield row


@endpoint("GET")
@transaction.atomic
def project_counts(request, data):
    """Count matches without shipping task details or Jira payloads to the project list."""
    require(not data and set(request.GET) <= {"date_by", "date_from", "date_to"}, "请只提供日期筛选")
    window = date_range(request.GET)
    require(window[0], "请选择日期范围")
    active = Project.objects.exclude(ARCHIVED)
    # The project page only renders remediation tasks after a group is switched to events.
    standard = active.exclude(group__kind="events")
    tasks = todos_query().filter(milestone__project_id__in=standard.values("pk"), milestone__deleted=False)
    counts = dict(dated_todos(tasks, window).values_list("milestone__project_id").annotate(total=Count("pk")))
    projects = {p.pk: p for p in active.filter(group__kind="events").select_related("group")}
    fixes = remediation_items(request.user, projects, set(), False, timezone.localdate(), True, window, "all", "")
    for row in fixes:
        for pid in set(row["project_ids"]):
            counts[pid] = counts.get(pid, 0) + 1
    return [{"project_id": pid, "count": counts[pid]} for pid in sorted(counts)]


@endpoint("GET")
def work_items(request, data, export=False):
    require(not data, "请使用查询参数")
    # One consistent snapshot for related lookups, no transaction during file generation.
    with transaction.atomic():
        rows = list(filtered_items(request.user, request.GET))
    if not export:
        return rows
    labels = {priority: label for label, priority in PRIORITIES.items()}
    return workbook_response(
        "统一待办清单",
        ["项目", "类型", "里程碑或事件", "待办标题", "跟进人账号", "跟进人", "状态", "优先级",
         "开始日期", "截止日期", "已逾期", "阻塞原因", "Jira 工单", "Jira 状态", "创建时间", "完成时间",
         "工作进展", "完成成果", "实际效果", "后续事项"],
        (("、".join(r["project_names"]), KIND_LABELS[r["item_kind"]], r.get("milestone_title") or r.get("event_title"),
          r["title"], r["assignee"], r["assignee_name"] or r["assignee"], STATES[r["status"]],
          labels.get(r["priority"], r["priority"]), r["start_date"], r["end_date"], "是" if r["overdue"] else "否",
          r["block_reason"], r["jira_key"], r["jira_status"],
          *(timezone.localtime(datetime.fromisoformat(r[k])).strftime("%Y-%m-%d %H:%M:%S") if r.get(k) else ""
            for k in ("created_at", "completed_at")),
          *(r.get(k, "") for k in ("progress", "outcome", "impact", "next_steps"))) for r in rows),
    )
