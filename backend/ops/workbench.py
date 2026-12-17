"""Personal work, reporting duties and risks in projects the user participates in."""

from collections import defaultdict
from datetime import datetime

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .analytics import health_rows, source_key
from .http import endpoint
from .models import Conclusion, CopiedReport, Meeting, Project, Report
from .remediation import meeting_event_query
from .work_items import ARCHIVED, KIND_LABELS, items_for, matches


def row(key, title, subtitle, route):
    return {"id": key, "title": title, "subtitle": subtitle, "route": route}


def card(key, label, rows):
    rows = list(rows)
    return {"key": key, "label": label, "count": len(rows), "rows": rows}


def project_route(pid, query="tab=overview"):
    return f"/projects/{pid}?{query}&from=%2Fworkbench"


def task_row(task):
    kind = task["item_kind"]
    query = (f"tab=milestones&ms={task['milestone_id']}" if kind == "todo"
             else f"tab=events&event={task['event_id']}")
    parts = [task["project_name"], KIND_LABELS[kind], task["assignee_name"] or task["assignee"]]
    if task["end_date"]:
        parts.append(task["end_date"] + " 到期")
    return row(f"{kind}-{task['id']}", task["title"], " · ".join(parts), project_route(task["project_id"], query))


def meeting_period(meeting):
    return meeting.kind, meeting.start_date, meeting.end_date


def reports_due(meetings, projects, items, conclusions, sources=None):
    """Pinned and automatic agendas share reports by period, except for meeting copies."""
    if not meetings or not projects:
        return
    periods = {meeting_period(meeting) for meeting in meetings}
    reports = {
        (meeting_period(r), r.project_id): r for r in Report.objects.filter(
            project_id__in=projects, start_date__in={period[1] for period in periods}
        ) if meeting_period(r) in periods
    }
    copies = {(r.meeting_id, r.project_id): r for r in CopiedReport.objects.filter(
        meeting_id__in=[m.pk for m in meetings], project_id__in=projects
    )}
    event_ids = {pk for pk, p in projects.items() if p["group__kind"] == "events"}
    pending, completed = set(), defaultdict(set)
    for item in items:
        pid = item["project_id"]
        if item["item_kind"] != "todo" or pid not in projects or pid in event_ids:
            continue
        if item["status"] != "done":
            pending.add(pid)
        elif item["completed_at"]:
            completed[pid].add(timezone.localdate(datetime.fromisoformat(item["completed_at"])))
    event_periods = {}
    for meeting in meetings:
        period = meeting_period(meeting)
        pinned = {p["project_id"] for p in meeting.agenda}
        excluded = set(meeting.excluded_ids)
        for pid, project in projects.items():
            if pid in excluded:
                continue
            report = copies.get((meeting.pk, pid)) or reports.get((period, pid))
            if report and report.submitted:
                continue
            if pid not in pinned:
                if meeting.status != "draft" or project["status"] != "active":
                    continue
                has_report = report and (report.progress or report.risk or report.plans)
                if not (has_report or (meeting.pk, pid) in conclusions or pid in pending):
                    if pid in event_ids:
                        window = period[1:]
                        if window not in event_periods:
                            event_periods[window] = set(meeting_event_query(event_ids, *window).order_by().values_list(
                                "project_id", flat=True))
                        if pid not in event_periods[window]:
                            continue
                    elif not any(meeting.start_date <= d <= meeting.end_date for d in completed[pid]):
                        continue
            if sources is not None:
                sources["reports", f"{meeting.pk}-{pid}"] = pid, project["name"], meeting.title
            yield row(f"{meeting.pk}-{pid}", project["name"], meeting.title,
                      f"/meetings/{meeting.pk}?view=reporter&p={pid}")


def pending_conclusions(user, meetings, mine, own_ids, sources=None):
    """Count a conclusion once, even when several of its execution items are outstanding."""
    tasks = {source_key(item): item["project_ids"] for item in mine}
    live = {m.pk: m for m in meetings}
    selected = (Q(meeting_id__in=live, project_id__in=own_ids) |
                Q(meeting_id__in=[m.pk for m in meetings if m.status == "live" and m.host_id == user.pk]))
    for kind in ("todo", "fix"):
        ids = [pk for source, pk in tasks if source == kind]
        kinds = ["todo"] if kind == "todo" else ["short", "long"]
        selected |= Q(links__source__in=kinds, links__task_id__in=ids)
    candidates = list(Conclusion.objects.filter(
        selected, meeting__voided_at__isnull=True, meeting__deletion__isnull=True,
        project__deleted_at__isnull=True, project__archived_at__isnull=True,
    ).exclude(project__status__in=("completed", "paused")).exclude(text="").select_related(
        "project").prefetch_related("links").distinct().order_by("-meeting_id", "pk"))
    ended = {m.pk: m for m in Meeting.objects.filter(
        pk__in={c.meeting_id for c in candidates} - live.keys(), status="ended", voided_at__isnull=True
    )}
    work, active = [], set()
    for conclusion in candidates:
        mid, pid = conclusion.meeting_id, conclusion.project_id
        meeting = live.get(mid) or ended.get(mid)
        if not meeting:
            continue
        if mid in live:
            if pid in meeting.excluded_ids or not (
                (meeting.status == "draft" and conclusion.project.status == "active")
                or any(p["project_id"] == pid for p in meeting.agenda)
            ):
                continue
            active.add((mid, pid))
            name, text = conclusion.project.name, conclusion.text
        else:
            original = next((p for p in (meeting.snapshot or {}).get("projects", [])
                             if str(p["id"]) == str(pid)), None)
            if not original:
                continue
            name, text = original["name"], original["report"].get("conclusion")
        if not text or not text.strip():
            continue
        links = list(conclusion.links.all())
        if links and not any(pid in tasks.get(("todo" if link.source == "todo" else "fix", link.task_id), [])
                             for link in links):
            continue
        if not links and mid not in live:
            continue
        if sources is not None:
            sources["conclusions", conclusion.pk] = pid, name, meeting.title
        work.append(row(conclusion.pk, text, f"{meeting.title} · {name}",
                        f"/meetings/{mid}?view=reporter&p={pid}"))
    return work, active


@endpoint("GET")
@transaction.atomic
def workbench(request, data):
    return board_data(request.user)


def board_data(user, *, sources=None):
    today = timezone.localdate()
    projects = {p["id"]: p for p in Project.objects.exclude(ARCHIVED).filter(
        Q(reporter=user) | Q(followers=user)
    ).distinct().order_by("pk").values("id", "name", "end_date", "status", "group__kind", "reporter_id")}
    owned = {pid: p for pid, p in projects.items() if p["reporter_id"] == user.pk}
    # A remediation can be assigned outside project membership. Keep both scopes explicit.
    mine = [r for r in items_for(user, scope="mine") if r["status"] != "done"]
    team = items_for(user, scope="team") if projects else []
    health, milestones = health_rows(list(projects.values()), team, today)
    meetings = list(Meeting.objects.filter(voided_at__isnull=True).exclude(status="ended")
                    .defer("snapshot").order_by("start_date", "pk"))
    attending = set(user.meetings.filter(voided_at__isnull=True).exclude(status="ended").values_list("pk", flat=True))
    my_meetings = [m for m in meetings if m.pk in attending or m.host_id == user.pk]
    # A brief needs the exact same authorized records, without parsing display subtitles.
    if sources is not None:
        for task in (*team, *mine):
            sources["task", f"{task['item_kind']}-{task['id']}"] = task
        for milestone in milestones:
            sources["milestones", milestone.pk] = milestone
        for meeting in my_meetings:
            sources["meetings", meeting.pk] = meeting
    conclusions, active = pending_conclusions(user, meetings, mine, owned.keys(), sources)
    return {"today": today.isoformat(), "groups": [
        {"key": "mine", "label": "我的工作", "items": [
            card("pending", "全部未完成事项", map(task_row, mine)),
            *[card(kind, label, (task_row(r) for r in mine if r["item_kind"] == kind))
              for kind, label in KIND_LABELS.items()],
            card("meetings", "待参加会议", (
                row(m.pk, m.title, f"{m.start_date} 至 {m.end_date}", f"/meetings/{m.pk}")
                for m in my_meetings
            )),
        ]},
        {"key": "today", "label": "今日重点", "items": [
            *[card(key, label, (task_row(r) for r in mine if matches(r, key, today))) for key, label in (
                ("today", "今天到期"), ("due_soon", "三天内到期"), ("overdue", "已逾期")
            )],
            card("reports", "待提交汇报", reports_due(meetings, owned, team, active, sources)),
            card("conclusions", "待处理会议结论", conclusions),
        ]},
        {"key": "risks", "label": "项目风险", "items": [
            card("delayed", "已延期项目", (
                row(pid, p["name"], f"已延期 {(today - p['end_date']).days} 天", project_route(pid))
                for pid, p in projects.items() if p["end_date"] and p["end_date"] < today
            )),
            card("blocked", "阻塞事项", (task_row(r) for r in team if matches(r, "blocked", today))),
            card("stale", "长期未更新项目", (
                row(p["id"], p["name"], f"已连续 {p['days_since_update']} 天未更新", project_route(p["id"]))
                for p in health if (p["days_since_update"] or 0) >= 14
            )),
            card("jira_error", "Jira 同步异常", (task_row(r) for r in team if matches(r, "jira_error", today))),
            card("milestones", "未完成里程碑", (
                row(m.pk, m.title, projects[m.project_id]["name"],
                    project_route(m.project_id, f"tab=milestones&ms={m.pk}")) for m in milestones
            )),
        ]},
    ]}
