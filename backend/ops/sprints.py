"""Lightweight project sprint war room and 4-color risk Gantt aggregation.

Supports both standard projects (Milestone -> Todo) and event maintenance projects
(ProjectEvent -> short/long RemediationTask) without adding any new database tables.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Count, F, Prefetch, Q
from django.utils import timezone

from .http import endpoint, positive_query_int, stamp
from .jira_create_api import gateway_enabled
from .jira_permissions import linked_assignee
from .models import Milestone, Project, ProjectEvent, RemediationTask
from .projects import can_manage_project
from .read import todos_query
from .remediation import case_of, events_query, identity, task_counts
from .work_items import ARCHIVED, remediation_times

RISK_RANK = {"red": 0, "orange": 1, "yellow": 2, "green": 3, "done": 4}
BUCKET_RANK = {"overdue": 0, "blocked": 1, "today": 2, "later": 3, "yesterday_done": 4, "done": 5}
OVERLOAD_THRESHOLD = 3


def _safe_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return timezone.localdate(value) if timezone.is_aware(value) else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            if len(raw) == 10:
                return date.fromisoformat(raw)
            parsed = datetime.fromisoformat(raw)
            return timezone.localdate(parsed) if timezone.is_aware(parsed) else parsed.date()
        except ValueError:
            return None
    return None


def _classify_task(
    *,
    done,
    status,
    start_date,
    end_date,
    block_reason,
    completed_date,
    milestone_end,
    target_date,
    today,
):
    """Classify a task into 4 risk colors + daily standup fast-pass bucket."""
    if done:
        yesterday = today - timedelta(days=1)
        bucket = "yesterday_done" if (completed_date and yesterday <= completed_date <= today) else "done"
        return "done", [], 0, bucket

    block_text = (block_reason or "").strip()
    overdue_days = (today - end_date).days if (end_date and end_date < today) else 0
    is_overdue = overdue_days > 0
    exceeds_target = bool(end_date and target_date and end_date > target_date)
    exceeds_milestone = bool(end_date and milestone_end and end_date > milestone_end)
    is_blocked = bool(block_text)
    due_soon_limit = today + timedelta(days=2)
    is_due_soon = bool(end_date and today <= end_date <= due_soon_limit)
    is_late_start = bool(start_date and start_date < today and status == "open")

    reasons = []
    if is_overdue:
        reasons.append(f"已逾期 {overdue_days} 天")
    if exceeds_target:
        reasons.append(f"超出冲刺目标日 {target_date.isoformat()}")
    if exceeds_milestone:
        reasons.append(f"超出里程碑截止日 {milestone_end.isoformat()}")
    if is_blocked:
        reasons.append(f"阻塞：{block_text}")
    if is_due_soon:
        delta = (end_date - today).days
        reasons.append("今日到期" if delta == 0 else f"{delta} 天内到期")
    if is_late_start:
        reasons.append("已过计划开始日但尚未启动")
    if end_date is None:
        reasons.append("未设截止日期")

    if is_overdue or exceeds_target or exceeds_milestone:
        risk_level = "red"
    elif is_blocked:
        risk_level = "orange"
    elif is_due_soon or is_late_start:
        risk_level = "yellow"
    else:
        risk_level = "green"

    if is_overdue:
        bucket = "overdue"
    elif is_blocked:
        bucket = "blocked"
    elif (
        is_due_soon
        or is_late_start
        or exceeds_target
        or exceeds_milestone
        or (start_date and end_date and start_date <= today <= end_date)
    ):
        bucket = "today"
    else:
        bucket = "later"

    return risk_level, reasons, overdue_days, bucket


def _stats_for_items(items):
    total = len(items)
    done = sum(1 for item in items if item["done"])
    open_count = total - done
    red = sum(1 for item in items if item["risk_level"] == "red")
    orange = sum(1 for item in items if item["risk_level"] == "orange")
    yellow = sum(1 for item in items if item["risk_level"] == "yellow")
    green = sum(1 for item in items if item["risk_level"] == "green")
    overdue = sum(1 for item in items if not item["done"] and item["overdue_days"] > 0)
    blocked = sum(1 for item in items if not item["done"] and bool(item["block_reason"]))
    unscheduled = sum(1 for item in items if not item["done"] and not item["has_schedule"])
    pct = round(done * 100 / total) if total else 0
    return {
        "total": total,
        "open": open_count,
        "done": done,
        "red": red,
        "orange": orange,
        "yellow": yellow,
        "green": green,
        "overdue": overdue,
        "blocked": blocked,
        "unscheduled": unscheduled,
        "completion_pct": pct,
    }


def _project_risk(stats):
    if stats["red"] > 0:
        return "red"
    if stats["orange"] > 0:
        return "orange"
    if stats["yellow"] > 0:
        return "yellow"
    return "green"


def _todo_visual_range(task, created_date):
    if task.end_date is None:
        return None, None, False
    if task.start_date:
        start = min(task.start_date, task.end_date)
    elif created_date and created_date <= task.end_date:
        start = created_date
    else:
        start = task.end_date
    return start, task.end_date, True


def _remediation_visual_range(task, jira_start, created_date, occurred_date):
    if task.due_date is None:
        return None, None, False
    end = task.due_date
    if jira_start and jira_start <= end:
        start = jira_start
    elif created_date and created_date <= end:
        start = created_date
    elif occurred_date and occurred_date <= end:
        start = occurred_date
    else:
        start = end - timedelta(days=3)
    return start, end, True


def prune_sprint_scope(*, project=None, milestone_id=None, todo_id=None, event_id=None, task_id=None, incident_id=None):
    """Remove deleted milestone/todo/event/task IDs from Project.sprint_scope inside the active transaction."""
    if project is not None:
        targets = [project]
    elif incident_id is not None:
        pids = list(
            ProjectEvent.objects.filter(incident_id=incident_id)
            .values_list("project_id", flat=True)
            .distinct()
        )
        targets = list(Project.all_objects.select_for_update().filter(pk__in=pids).order_by("pk")) if pids else []
    elif event_id is not None:
        pid = ProjectEvent.objects.filter(pk=event_id).values_list("project_id", flat=True).first()
        targets = list(Project.all_objects.select_for_update().filter(pk=pid)) if pid else []
    else:
        return

    for p in targets:
        raw = p.sprint_scope
        if not isinstance(raw, dict) or not raw:
            continue
        updated = dict(raw)
        changed = False
        if milestone_id is not None and isinstance(updated.get("milestone_ids"), list):
            next_ms = [x for x in updated["milestone_ids"] if x != milestone_id]
            if len(next_ms) != len(updated["milestone_ids"]):
                changed = True
                if next_ms:
                    updated["milestone_ids"] = next_ms
                else:
                    updated.pop("milestone_ids", None)
        if todo_id is not None and isinstance(updated.get("todo_ids"), list):
            next_td = [x for x in updated["todo_ids"] if x != todo_id]
            if len(next_td) != len(updated["todo_ids"]):
                changed = True
                if next_td:
                    updated["todo_ids"] = next_td
                else:
                    updated.pop("todo_ids", None)
        if event_id is not None and task_id is None:
            if isinstance(updated.get("event_ids"), list):
                next_ev = [x for x in updated["event_ids"] if x != event_id]
                if len(next_ev) != len(updated["event_ids"]):
                    changed = True
                    if next_ev:
                        updated["event_ids"] = next_ev
                    else:
                        updated.pop("event_ids", None)
            if isinstance(updated.get("event_plans"), list):
                next_ep = [x for x in updated["event_plans"] if not (isinstance(x, dict) and x.get("event_id") == event_id)]
                if len(next_ep) != len(updated["event_plans"]):
                    changed = True
                    if next_ep:
                        updated["event_plans"] = next_ep
                    else:
                        updated.pop("event_plans", None)
            if isinstance(updated.get("task_ids"), list):
                next_tk = [x for x in updated["task_ids"] if not (isinstance(x, dict) and x.get("event_id") == event_id)]
                if len(next_tk) != len(updated["task_ids"]):
                    changed = True
                    if next_tk:
                        updated["task_ids"] = next_tk
                    else:
                        updated.pop("task_ids", None)
        if task_id is not None and isinstance(updated.get("task_ids"), list):
            next_tk = [x for x in updated["task_ids"] if not (isinstance(x, dict) and x.get("task_id") == task_id)]
            if len(next_tk) != len(updated["task_ids"]):
                changed = True
                if next_tk:
                    updated["task_ids"] = next_tk
                else:
                    updated.pop("task_ids", None)
        if changed:
            p.sprint_scope = updated
            p.save(update_fields=["sprint_scope"])


def _parse_project_scope(project):
    raw = project.sprint_scope if isinstance(project.sprint_scope, dict) else {}
    order = raw.get("order") if type(raw.get("order")) is int and raw.get("order") >= 0 else None
    is_events = bool(project.group_id and project.group.kind == "events")
    if is_events:
        event_ids = {v for v in (raw.get("event_ids") or []) if type(v) is int and v > 0}
        event_plans = {
            (e["event_id"], e["plan"])
            for e in (raw.get("event_plans") or [])
            if isinstance(e, dict) and type(e.get("event_id")) is int and e.get("plan") in ("short", "long")
        }
        task_pairs = {
            (e["event_id"], e["task_id"])
            for e in (raw.get("task_ids") or [])
            if isinstance(e, dict) and type(e.get("event_id")) is int and type(e.get("task_id")) is int
        }
        return {
            "has_filter": bool(event_ids or event_plans or task_pairs),
            "event_ids": event_ids,
            "event_plans": event_plans,
            "task_pairs": task_pairs,
            "milestone_ids": set(),
            "todo_ids": set(),
            "order": order,
        }
    milestone_ids = {v for v in (raw.get("milestone_ids") or []) if type(v) is int and v > 0}
    todo_ids = {v for v in (raw.get("todo_ids") or []) if type(v) is int and v > 0}
    return {
        "has_filter": bool(milestone_ids or todo_ids),
        "event_ids": set(),
        "event_plans": set(),
        "task_pairs": set(),
        "milestone_ids": milestone_ids,
        "todo_ids": todo_ids,
        "order": order,
    }


def _build_standard_groups(project, user, is_proj_mgr, is_following, target_date, today, scope_filter=None):
    groups = []
    all_items = []
    ms_filter = scope_filter["milestone_ids"] if scope_filter else set()
    todo_filter = scope_filter["todo_ids"] if scope_filter else set()
    for milestone in project.sprint_milestones:
        whole_ms = not scope_filter or milestone.pk in ms_filter
        raw_todos = sorted(
            milestone.sprint_todos,
            key=lambda t: (
                t.start_date or t.end_date or date.max,
                t.end_date or date.max,
                t.pk,
            ),
        )
        if not whole_ms:
            raw_todos = [t for t in raw_todos if t.pk in todo_filter]
            if not raw_todos:
                continue
        m_items = []
        for todo in raw_todos:
            created_date = _safe_date(todo.created_at)
            completed_date = _safe_date(todo.completed_at)
            v_start, v_end, has_schedule = _todo_visual_range(todo, created_date)
            risk_level, reasons, overdue_days, bucket = _classify_task(
                done=todo.status == "done",
                status=todo.status,
                start_date=todo.start_date,
                end_date=todo.end_date,
                block_reason=todo.block_reason,
                completed_date=completed_date,
                milestone_end=milestone.end_date,
                target_date=target_date,
                today=today,
            )
            own = todo.assignee_id == user.pk
            can_edit = is_proj_mgr or (own and is_following)
            assignee_login, assignee_name = identity(todo.assignee)
            row = {
                "id": f"todo-{todo.pk}",
                "raw_id": todo.pk,
                "dedup_key": f"todo:{todo.pk}",
                "item_kind": "todo",
                "project_id": project.pk,
                "project_name": project.name,
                "group_id": f"m-{milestone.pk}",
                "group_title": milestone.title,
                "milestone_id": milestone.pk,
                "event_id": None,
                "plan": None,
                "title": todo.title,
                "assignee": assignee_login,
                "assignee_name": assignee_name,
                "priority": todo.priority,
                "status": todo.status,
                "done": todo.status == "done",
                "start_date": stamp(todo.start_date),
                "end_date": stamp(todo.end_date),
                "visual_start_date": stamp(v_start),
                "visual_end_date": stamp(v_end),
                "has_schedule": has_schedule,
                "block_reason": todo.block_reason,
                "jira_key": todo.jira_key,
                "jira_status": todo.jira_status,
                "jira_gateway": todo.jira_gateway or (todo.sync_state == "unlinked" and gateway_enabled()),
                "jira_assignee_account": linked_assignee(todo),
                "completed_at": stamp(todo.completed_at),
                "created_at": stamp(todo.created_at),
                "version": todo.version,
                "can_edit": can_edit,
                "can_toggle": can_edit,
                "risk_level": risk_level,
                "risk_reasons": reasons,
                "overdue_days": overdue_days,
                "daily_bucket": bucket,
                "assignee_overloaded": False,
                "assignee_load_count": 0,
            }
            m_items.append(row)
            all_items.append(row)

        m_assignee, m_assignee_name = identity(milestone.assignee)
        groups.append({
            "id": f"m-{milestone.pk}",
            "kind": "milestone",
            "raw_id": milestone.pk,
            "title": milestone.title,
            "assignee": m_assignee or None,
            "assignee_name": m_assignee_name,
            "start_date": stamp(milestone.start_date),
            "end_date": stamp(milestone.end_date),
            "occurred_at": None,
            "level": "",
            "system": "",
            "jira_key": None,
            "report_stage": "",
            "shared_project_count": 1,
            "stats": _stats_for_items(m_items),
            "items": m_items,
        })
    return groups, all_items


def _build_event_groups(
    project,
    events,
    tasks_by_case,
    created_map,
    completed_map,
    shared_counts,
    user,
    is_proj_mgr,
    target_date,
    today,
    scope_filter=None,
):
    groups = []
    all_items = []
    ev_ids = scope_filter["event_ids"] if scope_filter else set()
    ev_plans = scope_filter["event_plans"] if scope_filter else set()
    task_pairs = scope_filter["task_pairs"] if scope_filter else set()

    for event in events:
        whole_event = not scope_filter or event.pk in ev_ids
        allowed_plans = {pl for (eid, pl) in ev_plans if eid == event.pk}
        allowed_tids = {tid for (eid, tid) in task_pairs if eid == event.pk}
        if not whole_event and not allowed_plans and not allowed_tids:
            continue
        case = case_of(event)
        raw_tasks = tasks_by_case.get(case.pk, []) if case else []
        if not whole_event:
            raw_tasks = [t for t in raw_tasks if t.plan in allowed_plans or t.pk in allowed_tids]
        raw_tasks = sorted(
            raw_tasks,
            key=lambda t: (0 if t.plan == "short" else 1, t.due_date or date.max, t.pk),
        )
        occurred_date = _safe_date(event.occurred_at)
        case_owner = case.owner if case else (event.recorder or project.reporter)
        owner_login, owner_name = identity(case_owner)
        manage_case = is_proj_mgr or bool(case_owner and case_owner.pk == user.pk)

        e_items = []
        v_starts, v_ends = [], []
        for task in raw_tasks:
            job = getattr(task, "jira", None)
            jira_start = _safe_date(job.payload.get("start_date")) if (job and isinstance(job.payload, dict)) else None
            created_ts = created_map.get(task.pk)
            completed_ts = completed_map.get(task.pk)
            created_date = _safe_date(created_ts)
            completed_date = _safe_date(completed_ts)
            v_start, v_end, has_schedule = _remediation_visual_range(
                task, jira_start, created_date, occurred_date
            )
            if v_start:
                v_starts.append(v_start)
            if v_end:
                v_ends.append(v_end)
            status = "done" if task.done else "open"
            risk_level, reasons, overdue_days, bucket = _classify_task(
                done=task.done,
                status=status,
                start_date=jira_start,
                end_date=task.due_date,
                block_reason=task.block_reason,
                completed_date=completed_date,
                milestone_end=None,
                target_date=target_date,
                today=today,
            )
            assignee_login, assignee_name = identity(task.assignee)
            can_edit = manage_case
            can_toggle = manage_case or (task.assignee_id == user.pk)
            row = {
                "id": f"fix-{project.pk}-{event.pk}-{task.pk}",
                "raw_id": task.pk,
                "dedup_key": f"fix:{task.pk}",
                "item_kind": f"{task.plan}_remediation",
                "project_id": project.pk,
                "project_name": project.name,
                "group_id": f"e-{event.pk}",
                "group_title": event.title,
                "milestone_id": None,
                "event_id": event.pk,
                "plan": task.plan,
                "title": task.title,
                "assignee": assignee_login,
                "assignee_name": assignee_name,
                "priority": task.priority,
                "status": status,
                "done": task.done,
                "start_date": stamp(jira_start),
                "end_date": stamp(task.due_date),
                "visual_start_date": stamp(v_start),
                "visual_end_date": stamp(v_end),
                "has_schedule": has_schedule,
                "block_reason": task.block_reason,
                "jira_key": job.jira_key if job else None,
                "jira_status": job.jira_status if job else "",
                "completed_at": completed_ts,
                "created_at": created_ts,
                "version": task.version,
                "can_edit": can_edit,
                "can_toggle": can_toggle,
                "risk_level": risk_level,
                "risk_reasons": reasons,
                "overdue_days": overdue_days,
                "daily_bucket": bucket,
                "assignee_overloaded": False,
                "assignee_load_count": 0,
            }
            e_items.append(row)
            all_items.append(row)

        g_start = min(v_starts) if v_starts else occurred_date
        g_end = max(v_ends) if v_ends else occurred_date
        groups.append({
            "id": f"e-{event.pk}",
            "kind": "event",
            "raw_id": event.pk,
            "title": event.title,
            "assignee": owner_login or None,
            "assignee_name": owner_name,
            "start_date": stamp(g_start),
            "end_date": stamp(g_end),
            "occurred_at": stamp(timezone.localtime(event.occurred_at)) if event.occurred_at else None,
            "level": event.incident.level if event.incident_id else "",
            "system": event.incident.system if event.incident_id else "",
            "jira_key": event.incident.jira_key if event.incident_id else None,
            "report_stage": (case.report_stage if case and case.report_stage else "draft"),
            "shared_project_count": shared_counts.get(event.incident_id, 1) if event.incident_id else 1,
            "stats": _stats_for_items(e_items),
            "items": e_items,
        })
    return groups, all_items


def _dedup_items(project_rows):
    """Deduplicate shared incident remediation tasks, preserving highest severity risk."""
    deduped = {}
    for proj in project_rows:
        for group in proj["groups"]:
            for item in group["items"]:
                key = item["dedup_key"]
                existing = deduped.get(key)
                if existing is None or RISK_RANK[item["risk_level"]] < RISK_RANK[existing["risk_level"]]:
                    deduped[key] = item
    return list(deduped.values())


def _compute_overload(project_rows, deduped_items, today):
    """Compute rolling 3-day [today, today+2d] concurrency load per assignee."""
    window_end = today + timedelta(days=2)
    by_person = {}
    for item in deduped_items:
        login = item["assignee"]
        if not login or item["done"]:
            continue
        entry = by_person.setdefault(
            login,
            {
                "assignee": login,
                "assignee_name": item["assignee_name"] or login,
                "active_3d_count": 0,
                "overdue_count": 0,
                "blocked_count": 0,
                "open_total": 0,
                "overloaded": False,
            },
        )
        entry["open_total"] += 1
        if item["overdue_days"] > 0:
            entry["overdue_count"] += 1
        if item["block_reason"]:
            entry["blocked_count"] += 1

        v_start = _safe_date(item["visual_start_date"])
        v_end = _safe_date(item["visual_end_date"])
        end_d = _safe_date(item["end_date"])
        in_3d = (
            item["overdue_days"] > 0
            or (end_d is not None and today <= end_d <= window_end)
            or (v_start is not None and v_end is not None and v_start <= window_end and v_end >= today)
        )
        if in_3d:
            entry["active_3d_count"] += 1

    for entry in by_person.values():
        entry["overloaded"] = entry["active_3d_count"] >= OVERLOAD_THRESHOLD

    for proj in project_rows:
        for group in proj["groups"]:
            for item in group["items"]:
                entry = by_person.get(item["assignee"])
                if entry and not item["done"]:
                    item["assignee_overloaded"] = entry["overloaded"]
                    item["assignee_load_count"] = entry["active_3d_count"]

    loads = sorted(
        by_person.values(),
        key=lambda r: (-r["active_3d_count"], -r["overdue_count"], -r["open_total"], r["assignee"]),
    )
    return loads


@endpoint("GET")
@transaction.atomic
def board(request, data):
    today = timezone.localdate()
    user = request.user
    project_id_raw = request.GET.get("project_id")
    single_project_id = positive_query_int(project_id_raw, "project_id") if project_id_raw else None
    all_scope = request.GET.get("all_scope") == "1"

    milestones_qs = (
        Milestone.objects.filter(deleted=False)
        .select_related("assignee")
        .order_by("order", "pk")
        .prefetch_related(
            Prefetch(
                "todos",
                queryset=todos_query().order_by("pk"),
                to_attr="sprint_todos",
            )
        )
    )
    base_qs = (
        Project.objects.select_related("group", "reporter")
        .prefetch_related(
            "followers",
            Prefetch("milestones", queryset=milestones_qs, to_attr="sprint_milestones"),
        )
        .order_by(F("group__order").asc(nulls_last=True), F("group_id").asc(nulls_last=True), "pk")
    )

    if single_project_id is not None:
        all_pool = [base_qs.get(pk=single_project_id)]
        target_projects = all_pool
    else:
        all_pool = list(base_qs.exclude(ARCHIVED))
        target_projects = [p for p in all_pool if p.sprint_active]

    # Preload events for ALL event projects in pool (candidates + target_projects) in one batch.
    pool_event_project_ids = [p.pk for p in all_pool if p.group_id and p.group.kind == "events"]
    target_event_project_ids = {p.pk for p in target_projects if p.group_id and p.group.kind == "events"}
    events_by_project = defaultdict(list)
    tasks_by_case = defaultdict(list)
    created_map, completed_map = {}, {}
    shared_counts = {}
    event_case_stats = {}

    if pool_event_project_ids:
        all_events = list(
            events_query()
            .filter(project_id__in=pool_event_project_ids)
            .order_by("-occurred_at", "-pk")
        )
        pool_case_ids = []
        target_case_ids = []
        target_incident_ids = set()
        for ev in all_events:
            events_by_project[ev.project_id].append(ev)
            case = case_of(ev)
            if case:
                pool_case_ids.append(case.pk)
                if ev.project_id in target_event_project_ids:
                    target_case_ids.append(case.pk)
            if ev.incident_id and ev.project_id in target_event_project_ids:
                target_incident_ids.add(ev.incident_id)
        if pool_case_ids:
            event_case_stats = task_counts(pool_case_ids)
            rem_tasks = list(
                RemediationTask.objects.filter(remediation_id__in=pool_case_ids)
                .select_related("assignee", "jira")
                .order_by("pk")
            )
            for t in rem_tasks:
                tasks_by_case[t.remediation_id].append(t)
            target_task_ids = [t.pk for t in rem_tasks if t.remediation_id in set(target_case_ids)]
            if target_task_ids:
                created_map, completed_map = remediation_times(target_task_ids)
        if target_incident_ids:
            shared_counts = dict(
                events_query()
                .filter(incident_id__in=target_incident_ids)
                .order_by()
                .values_list("incident_id")
                .annotate(n=Count("pk"))
            )

    # Build 3-level scope_options (milestones->todos or sub-events->short/long plans->tasks) for drag builder.
    scope_options_by_project = {}
    for p in all_pool:
        if p.group_id and p.group.kind == "events":
            opts = []
            for ev in events_by_project.get(p.pk, []):
                case = case_of(ev)
                st = event_case_stats.get(case.pk, {}) if case else {}
                total_cnt = st.get("total", 0)
                done_cnt = st.get("completed", 0)
                case_tasks = sorted(
                    tasks_by_case.get(case.pk, []) if case else [],
                    key=lambda t: (0 if t.plan == "short" else 1, t.due_date or date.max, t.pk),
                )
                plans_list = []
                for plan_key, plan_label in (("short", "短期整改"), ("long", "长期整改")):
                    p_tasks = [t for t in case_tasks if t.plan == plan_key]
                    if not p_tasks:
                        continue
                    p_done = sum(1 for t in p_tasks if t.done)
                    p_over = sum(1 for t in p_tasks if not t.done and t.due_date and t.due_date < today)
                    plans_list.append({
                        "plan": plan_key,
                        "label": plan_label,
                        "open_count": len(p_tasks) - p_done,
                        "total_count": len(p_tasks),
                        "overdue_count": p_over,
                        "tasks": [
                            {
                                "id": t.pk,
                                "title": t.title,
                                "plan": t.plan,
                                "assignee_name": identity(t.assignee)[1],
                                "end_date": stamp(t.due_date),
                                "done": t.done,
                                "overdue": bool(not t.done and t.due_date and t.due_date < today),
                                "blocked": bool(not t.done and t.block_reason),
                            }
                            for t in p_tasks
                        ],
                    })
                opts.append({
                    "id": ev.pk,
                    "kind": "event",
                    "title": ev.title,
                    "jira_key": ev.incident.jira_key if ev.incident_id else None,
                    "level": ev.incident.level if ev.incident_id else "",
                    "meta": stamp(timezone.localtime(ev.occurred_at))[:10] if ev.occurred_at else "",
                    "open_count": total_cnt - done_cnt,
                    "total_count": total_cnt,
                    "overdue_count": st.get("overdue", 0),
                    "plans": plans_list,
                    "tasks": [],
                })
            scope_options_by_project[p.pk] = opts
        else:
            opts = []
            for m in p.sprint_milestones:
                total_cnt = len(m.sprint_todos)
                done_cnt = sum(1 for t in m.sprint_todos if t.status == "done")
                overdue_cnt = sum(
                    1 for t in m.sprint_todos if t.status != "done" and t.end_date and t.end_date < today
                )
                meta = (
                    f"{stamp(m.start_date) or '—'} ~ {stamp(m.end_date) or '—'}"
                    if (m.start_date or m.end_date)
                    else "未设周期"
                )
                ordered_todos = sorted(
                    m.sprint_todos,
                    key=lambda t: (t.status == "done", t.end_date or date.max, t.pk),
                )
                opts.append({
                    "id": m.pk,
                    "kind": "milestone",
                    "title": m.title,
                    "jira_key": None,
                    "level": "",
                    "meta": meta,
                    "open_count": total_cnt - done_cnt,
                    "total_count": total_cnt,
                    "overdue_count": overdue_cnt,
                    "plans": [],
                    "tasks": [
                        {
                            "id": t.pk,
                            "title": t.title,
                            "plan": None,
                            "assignee_name": identity(t.assignee)[1],
                            "end_date": stamp(t.end_date),
                            "done": t.status == "done",
                            "overdue": bool(t.status != "done" and t.end_date and t.end_date < today),
                            "blocked": bool(t.status != "done" and t.block_reason),
                        }
                        for t in ordered_todos
                    ],
                })
            scope_options_by_project[p.pk] = opts

    candidates = []
    if single_project_id is None:
        for p in all_pool:
            r_login, r_name = identity(p.reporter)
            candidates.append({
                "id": p.pk,
                "name": p.name,
                "group_id": p.group_id,
                "group_name": p.group.name if p.group_id else "未分组",
                "group_kind": p.group.kind if p.group_id else "standard",
                "status": p.status,
                "start_date": stamp(p.start_date),
                "end_date": stamp(p.end_date),
                "sprint_active": p.sprint_active,
                "sprint_target_date": stamp(p.sprint_target_date),
                "sprint_scope": p.sprint_scope or {},
                "scope_options": scope_options_by_project.get(p.pk, []),
                "reporter": r_login,
                "reporter_name": r_name,
                "can_manage": can_manage_project(user, p),
                "version": p.version,
            })

    is_admin = user.effective_role == "admin"
    is_sre = user.effective_role == "sre"

    project_rows = []
    for idx, p in enumerate(target_projects):
        follower_ids = {u.pk for u in p.followers.all()}
        is_following = user.pk in follower_ids
        is_reporter = p.reporter_id == user.pk
        involved = is_reporter or is_following
        is_proj_mgr = is_admin or (is_sre and involved)
        can_manage_proj = is_reporter or is_proj_mgr
        group_kind = p.group.kind if p.group_id else "standard"
        target_date = p.sprint_target_date or p.end_date
        parsed_scope = _parse_project_scope(p)
        apply_scope = parsed_scope["has_filter"] and not all_scope
        opts = scope_options_by_project.get(p.pk, [])
        if group_kind == "events":
            valid_eids = {o["id"] for o in opts}
            valid_plan_pairs = {(o["id"], pl["plan"]) for o in opts for pl in o.get("plans", [])}
            valid_task_pairs = {
                (o["id"], t["id"]) for o in opts for pl in o.get("plans", []) for t in pl.get("tasks", [])
            }
            selected_cnt = (
                len(parsed_scope["event_ids"] & valid_eids)
                + len(parsed_scope["event_plans"] & valid_plan_pairs)
                + len(parsed_scope["task_pairs"] & valid_task_pairs)
            )
            groups, items = _build_event_groups(
                p,
                events_by_project.get(p.pk, []),
                tasks_by_case,
                created_map,
                completed_map,
                shared_counts,
                user,
                is_proj_mgr,
                target_date,
                today,
                scope_filter=parsed_scope if apply_scope else None,
            )
        else:
            valid_mids = {o["id"] for o in opts}
            valid_tids = {t["id"] for o in opts for t in o["tasks"]}
            selected_cnt = len(parsed_scope["milestone_ids"] & valid_mids) + len(parsed_scope["todo_ids"] & valid_tids)
            groups, items = _build_standard_groups(
                p,
                user,
                is_proj_mgr,
                is_following,
                target_date,
                today,
                scope_filter=parsed_scope if apply_scope else None,
            )

        p_stats = _stats_for_items(items)
        r_login, r_name = identity(p.reporter)
        project_rows.append({
            "id": p.pk,
            "name": p.name,
            "group_id": p.group_id,
            "group_name": p.group.name if p.group_id else "未分组",
            "group_kind": group_kind,
            "status": p.status,
            "archived": bool(p.archived_at or p.status in ("completed", "paused")),
            "reporter": r_login,
            "reporter_name": r_name,
            "followers": [u.username for u in p.followers.all()],
            "start_date": stamp(p.start_date),
            "end_date": stamp(p.end_date),
            "sprint_active": p.sprint_active,
            "sprint_target_date": stamp(p.sprint_target_date),
            "sprint_scope": p.sprint_scope or {},
            "scope_options": opts,
            "scope_selected_count": selected_cnt,
            "scope_total_count": len(opts),
            "scope_filtered": apply_scope,
            "scope_stale": bool(parsed_scope["has_filter"] and selected_cnt == 0),
            "target_date": stamp(target_date),
            "days_to_target": (target_date - today).days if target_date else None,
            "risk": p.risk,
            "version": p.version,
            "can_manage": can_manage_proj,
            "project_risk": _project_risk(p_stats),
            "stats": p_stats,
            "groups": groups,
            "_custom_order": parsed_scope["order"],
            "_order": idx,
        })

    if single_project_id is None:
        project_rows.sort(
            key=lambda r: (
                0 if r["_custom_order"] is not None else 1,
                r["_custom_order"] if r["_custom_order"] is not None else 0,
                RISK_RANK[r["project_risk"]],
                -r["stats"]["red"],
                -r["stats"]["overdue"],
                -r["stats"]["orange"],
                r["_order"],
            )
        )
    for row in project_rows:
        row.pop("_order", None)
        row.pop("_custom_order", None)

    deduped = _dedup_items(project_rows)
    person_loads = _compute_overload(project_rows, deduped, today)
    global_stats = _stats_for_items(deduped)
    summary = {
        **global_stats,
        "sprint_project_count": len(project_rows),
        "at_risk_projects": sum(1 for p in project_rows if p["project_risk"] in ("red", "orange")),
        "overloaded_people": sum(1 for p in person_loads if p["overloaded"]),
        "overload_threshold": OVERLOAD_THRESHOLD,
    }

    return {
        "today": today.isoformat(),
        "summary": summary,
        "person_loads": person_loads,
        "projects": project_rows,
        "candidates": candidates,
    }
