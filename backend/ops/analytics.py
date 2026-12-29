"""Project health and monthly trends computed over the same tasks as the desktop."""

from collections import Counter, defaultdict
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from .http import date_field, endpoint, local_date_bounds, manager, require
from .models import Audit, Milestone, Project, ProjectEvent, WorkHistory
from .work_items import ARCHIVED, due_soon, items_for, matches


def ratio(done, total):
    return round(100 * done / total, 1) if total else None


def source_key(row):
    return ("todo" if row["item_kind"] == "todo" else "fix", row["id"])


def project_activity(project_ids, items):
    """Combine scoped work updates with formal reports and shared event changes."""
    latest = {}
    blocked = {}
    facts = WorkHistory.objects.filter(project_id__in=project_ids).exclude(kind="note_version")
    actual = facts.filter(Q(snapshot__baseline__isnull=True) | Q(snapshot__baseline=False))
    for fact in actual.values("project_id").annotate(last=Max("at")):
        latest[fact["project_id"]] = timezone.localdate(fact["last"])

    def touch(pid, when):
        if pid in project_ids:
            latest[pid] = max(latest.get(pid, date.min), timezone.localdate(when))

    actions = Audit.objects.filter(
        Q(object_type="ProjectSummary") | Q(object_type="Meeting", action__in=("report", "conclusion"))
        | Q(object_type="EventRemediation"), result="success",
    )
    for fact in actions.values("after__project_id").annotate(last=Max("at")):
        touch(fact["after__project_id"], fact["last"])

    # Case-wide edits and deletion of the last task also change every live event link.
    activity = ProjectEvent.objects.filter(
        project_id__in=project_ids, project__group__kind="events",
    ).order_by().values("project_id").annotate(
        shared=Max("incident__remediation__activity_days__day"),
        manual=Max("private_remediation__activity_days__day"),
    )
    for event in activity:
        pid = event["project_id"]
        for day in (event["shared"], event["manual"]):
            if day:
                latest[pid] = max(latest.get(pid, date.min), day)

    # A task's age is not the age of a block. Reset the clock on unblock or completion.
    task_projects = {source_key(row): row["project_ids"] for row in items}
    blocked_todos = [r["id"] for r in items if r["item_kind"] == "todo" and r["block_reason"] and r["status"] != "done"]
    fix_ids = [r["id"] for r in items if r["item_kind"] != "todo"]
    changes = WorkHistory.objects.filter(
        Q(kind="todo", record_id__in=blocked_todos) | Q(kind="fix", record_id__in=fix_ids)
    ).order_by("at", "pk")
    for kind, pk, at, snapshot in changes.values_list("kind", "record_id", "at", "snapshot").iterator(chunk_size=500):
        key = kind, pk
        if kind == "fix" and not snapshot.get("baseline"):
            for pid in task_projects[key]:
                touch(pid, at)
        if snapshot.get("done") or not snapshot.get("block") or snapshot.get("deleted"):
            blocked.pop(key, None)
        else:
            blocked.setdefault(key, timezone.localdate(at))
    return latest, blocked


def unfinished_milestones(project_ids, items):
    pending = set()
    used = set()
    for row in items:
        if row["item_kind"] != "todo":
            continue
        used.add(row["milestone_id"])
        if row["status"] != "done":
            pending.add(row["milestone_id"])
    milestones = Milestone.objects.filter(deleted=False, project_id__in=project_ids).exclude(
        project__group__kind="events"
    ).exclude(pk__in=used - pending)
    return list(milestones.only("id", "title", "project_id", "end_date").order_by("pk"))


def classify(project, tasks, milestones, updated, blocks, today):
    levels = ("normal", "attention", "risk", "severe")
    reasons = []

    def reason(level, text):
        reasons.append((level, text))

    age = (today - updated).days if updated else None
    if age is not None and age >= 14:
        reason(1, f"已连续 {age} 天未更新")
    end = project["end_date"]
    if end and end < today:
        delay = (today - end).days
        reason(3 if delay >= 14 else 2, f"项目已延期 {delay} 天")
    late_milestones = [m for m in milestones if m.end_date and m.end_date < today]
    if late_milestones:
        reason(2, f"{len(late_milestones)} 个里程碑延期")
    pending = [item for item in tasks if item["status"] != "done"]
    due = sum(due_soon(item, today) for item in pending)
    overdue = sum(item["overdue"] for item in pending)
    blocked = [row for row in pending if row["block_reason"]]
    if due:
        reason(1, f"{due} 项在今天或未来 3 天到期")
    if overdue:
        reason(2, f"{overdue} 项已逾期")
    if blocked:
        age_days = max((today - blocks.get(source_key(row), today)).days for row in blocked)
        reason(3 if age_days >= 7 else 2, f"{len(blocked)} 项阻塞，最长 {age_days} 天")
    jira_errors = sum(matches(item, "jira_error", today) for item in tasks)
    if jira_errors:
        reason(2, f"{jira_errors} 项 Jira 同步异常")
    reasons.sort(key=lambda pair: -pair[0])
    total = len(tasks)
    done = total - len(pending)
    return {
        "id": project["id"], "name": project["name"],
        "health": levels[reasons[0][0]] if reasons else "normal",
        "health_reasons": [text for _, text in reasons], "days_since_update": age,
        "total": total, "done": done, "overdue": overdue, "blocked": len(blocked),
        "due_soon": due, "rate": ratio(done, total),
    }


def health_rows(projects, items, today):
    ids = {project["id"] for project in projects}
    if not ids:
        return [], []
    updated, blocks = project_activity(ids, items)
    tasks, milestones = defaultdict(list), defaultdict(list)
    for row in items:
        for project_id in row["project_ids"]:
            tasks[project_id].append(row)
    pending = unfinished_milestones(ids, items)
    for entry in pending:
        milestones[entry.project_id].append(entry)
    result = [classify(p, tasks[p["id"]], milestones[p["id"]], updated.get(p["id"]), blocks, today)
              for p in projects]
    return result, pending


def add_health(rows, user):
    projects = [{
        "id": row["id"], "name": row["name"], "end_date": date.fromisoformat(row["end_date"]) if row["end_date"] else None,
    } for row in rows if row["status"] not in ("paused", "completed") and not row.get("archived_at")]
    if not projects:
        return rows
    items = items_for(user, scope="all", project_ids=[p["id"] for p in projects], stats_only=True)
    stats, _ = health_rows(projects, items, timezone.localdate())
    by_project = {entry["id"]: entry for entry in stats}
    # Use the same bulk read as project health. Do not load every Jira job or payload.
    pending = defaultdict(list)
    if manager(user):
        for item in items:
            if item.get("needs_jira_verification"):
                pending[item["project_ids"][0]].append(item["id"])
    for row in rows:
        if row["id"] in by_project:
            values = by_project[row["id"]]
            ids = pending.get(row["id"])
            if ids and row.get("group_kind") != "events" and (
                row.get("reporter") == user.username or user.username in row.get("followers", ())
            ):
                row.update(jira_pending_count=len(ids), jira_pending_todo_id=min(ids))
            row.update({key: values[key] for key in ("health", "health_reasons", "days_since_update")})
    return rows


def timeline_counts(state, day):
    active = {pid: entry for pid, entry in state["project"].items()
              if not entry.get("archived") and entry.get("status") not in ("paused", "completed")}
    delayed = sum(bool(row.get("end") and row["end"] < day.isoformat()) for row in active.values())
    sources = {entry["source"] for entry in state["event"].values()
               if active.get(entry["pid"], {}).get("kind") == "events"}
    statuses = [task["done"] for task in state["todo"].values() if task["pid"] in active]
    statuses.extend(task["done"] for task in state["fix"].values() if task["source"] in sources)
    return {"month": day.strftime("%Y-%m"), "delayed": delayed, "rate": ratio(sum(statuses), len(statuses))}


def monthly_trend(today):
    days = [today]
    for _ in range(5):
        days.append(days[-1].replace(day=1) - timedelta(days=1))
    days.reverse()
    state = {kind: {} for kind in ("project", "event", "todo", "fix")}
    facts = WorkHistory.objects.filter(kind__in=state, at__lte=timezone.now()).order_by("at", "pk")
    # One chronological pass avoids loading the full history six times.
    changes = facts.values_list("kind", "record_id", "project_id", "at", "snapshot").iterator(chunk_size=1000)
    next_change = next(changes, None)
    trend = []
    for day in days:
        until = local_date_bounds(day, day)[1]
        while next_change and next_change[3] < until:
            kind, pk, pid, _, value = next_change
            if value.get("deleted"):
                state[kind].pop(pk, None)
            else:
                state[kind][pk] = {**value, "pid": pid}
            next_change = next(changes, None)
        trend.append(timeline_counts(state, day))
    return trend


def repeated_incidents(today):
    start, _ = local_date_bounds(today.replace(day=1), today)
    events = ProjectEvent.objects.filter(
        project__in=Project.objects.exclude(ARCHIVED).filter(group__kind="events"),
        occurred_at__gte=start, occurred_at__lte=timezone.now(),
    ).select_related("project", "incident").order_by("pk")
    repeated = {}
    for event in events:
        title = event.incident.reason if event.incident_id else event.title
        title = " ".join(title.split())
        if not title:
            continue
        group = repeated.setdefault(title.casefold(), {"title": title, "ids": set(), "projects": {}})
        group["ids"].add(("incident", event.incident_id) if event.incident_id else ("event", event.pk))
        project = group["projects"].setdefault(
            event.project_id, {"id": event.project_id, "name": event.project.name, "event_ids": []}
        )
        project["event_ids"].append(event.pk)
    result = [{"title": group["title"], "count": len(group["ids"]), "projects": list(group["projects"].values())}
              for group in repeated.values() if len(group["ids"]) > 1]
    return sorted(result, key=lambda row: (-row["count"], row["title"]))


def dashboard(user, *, include_trend=True):
    today = timezone.localdate()
    projects = list(Project.objects.exclude(ARCHIVED).order_by("pk").values("id", "name", "end_date"))
    items = items_for(user, scope="all", stats_only=True)
    health, _ = health_rows(projects, items, today)
    levels = Counter(row["health"] for row in health)
    stale = [row for row in health if (row["days_since_update"] or 0) >= 14]
    stale.sort(key=lambda row: -row["days_since_update"])
    load = {}
    buckets = {"1–3 天": 0, "4–7 天": 0, "8–14 天": 0, "15 天及以上": 0}
    remediation = {"total": 0, "done": 0, "short_total": 0, "short_done": 0, "long_total": 0, "long_done": 0}
    for task in items:
        done = task["status"] == "done"
        if task["item_kind"] != "todo":
            remediation["total"] += 1
            remediation["done"] += int(done)
            remediation[task["plan"] + "_total"] += 1
            remediation[task["plan"] + "_done"] += int(done)
        if done:
            continue
        person = load.setdefault(task["assignee"], {
            "assignee": task["assignee"], "name": task["assignee_name"] or task["assignee"],
            "open": 0, "overdue": 0, "blocked": 0,
        })
        person["open"] += 1
        person["blocked"] += int(bool(task["block_reason"]))
        if task["overdue"]:
            person["overdue"] += 1
            days = (today - date.fromisoformat(task["end_date"])).days
            label = "1–3 天" if days <= 3 else "4–7 天" if days <= 7 else "8–14 天" if days <= 14 else "15 天及以上"
            buckets[label] += 1
    remediation["rate"] = ratio(remediation["done"], remediation["total"])
    trend = monthly_trend(today) if include_trend else []
    warnings = []
    if trend and WorkHistory.objects.filter(kind="coverage", at__gte=local_date_bounds(date.fromisoformat(trend[0]["month"] + "-01"), today)[0]).exists():
        warnings.append("部分月份早于完整变更记录，趋势仅统计当时可核实的项目及事项。")
    return {
        "as_of": today.isoformat(), "projects": health, "trend": trend, "remediation": remediation,
        "health": {level: levels[level] for level in ("normal", "attention", "risk", "severe")},
        "load": sorted(load.values(), key=lambda row: (-row["open"], -row["overdue"], row["assignee"])),
        "overdue_distribution": [{"label": label, "count": n} for label, n in buckets.items()],
        "stale_projects": stale, "repeated_incidents": repeated_incidents(today), "warnings": warnings,
    }


@endpoint("GET")
@transaction.atomic
def analytics(request, data):
    start, end = (date_field(request.GET.get(key)) for key in ("event_start_date", "event_end_date"))
    require(not (start and end and start > end), "开始日期晚于结束日期")
    events = ProjectEvent.objects.filter(
        project__in=Project.objects.exclude(ARCHIVED).filter(group__kind="events")
    )
    if start:
        events = events.filter(occurred_at__gte=local_date_bounds(start, start)[0])
    if end:
        events = events.filter(occurred_at__lt=local_date_bounds(end, end)[1])
    # Only collected incidents share an identity. Manual records remain distinct even for identical titles.
    manual = Q(incident_id__isnull=True)
    active = Q(project__status="active")
    counts = events.aggregate(
        all=Count("incident_id", distinct=True) + Count("pk", filter=manual),
        active=Count("incident_id", distinct=True, filter=active) + Count("pk", filter=active & manual),
    )
    return {**dashboard(request.user), "event_counts": counts}
