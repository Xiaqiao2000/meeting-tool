"""Read-only summaries reuse each view's authorized dataset and original navigation targets."""
from collections import Counter, defaultdict

from django.utils import timezone

from . import analytics, meetings
from .work_items import KIND_LABELS, due_soon
from .workbench import board_data
from .writing_layout import Heading, cite, metric
from .writing_projects import live_reviews


def task_heading(task):
    return Heading(task["project_name"], task.get("milestone_title") or task.get("event_title") or "项目事项",
                   task["project_id"], task["milestone_id"] or task["event_id"])


def task_fields(task, today, extra=()):
    flags, details = [], []
    kind = task.get("item_kind", "todo")
    state = task["status"]
    status = meetings.status_name(state)
    if kind != "todo" and state == "open":
        status = "未完成"
    if state not in ("done", "deleted"):
        if task.get("overdue"):
            flags.append("已逾期")
        elif task.get("end_date") == today.isoformat():
            flags.append("今天到期")
        elif task.get("end_date") and due_soon(task, today):
            flags.append("三天内到期")
        if task.get("block_reason"):
            flags.append("阻塞")
            details.append("阻塞原因 " + task["block_reason"])
        if task.get("priority") == "urgent":
            flags.append("紧急")
    if task.get("sync_state") in ("failed", "uncertain"):
        flags.append("Jira 同步异常")
    urgent = bool(flags)
    if kind != "todo":
        flags.append(KIND_LABELS[kind])
    other = [name for pk, name in zip(task.get("project_ids", []), task.get("project_names", []))
             if pk != task["project_id"]]
    if other:
        details.append("同时关联 " + "、".join(other))
    for field, label in (("progress", "进展"), ("outcome", "成果"), ("impact", "效果"),
                         ("next_steps", "后续"), ("jira_status", "Jira")):
        if task.get(field):
            details.append(label + " " + task[field])
    return dict(owner=task.get("assignee_name") or task.get("assignee"), due=task.get("end_date"),
                status=status, flags=[*flags, *extra], detail="\n".join(details), urgent=urgent,
                section="risks" if urgent else "results" if state == "done" else "plans")


def workbench_facts(doc, user, lines, outline):
    sources = {}
    board = board_data(user, sources=sources)
    counts, seen, stages = {}, set(), set()
    today = timezone.localdate()
    for group in board["groups"]:
        for card in group["items"]:
            key, label = card["key"], card["label"]
            counts[key] = card["count"]
            metric(doc, key, label, card["count"])
            # Subsets of pending. Their deadlines and kind are already on the unique task row.
            if key in KIND_LABELS or key in ("today", "due_soon", "overdue"):
                continue
            for row in card["rows"]:
                pk, title, route = row["id"], row["title"], row["route"]
                if key in ("pending", "blocked", "jira_error"):
                    if pk in seen:
                        continue
                    seen.add(pk)
                    task = sources["task", pk]
                    stages.add(task["milestone_id"])
                    outline.add(task_heading(task), title, route, **task_fields(task, today))
                elif key == "meetings":
                    meeting = sources[key, pk]
                    when = (f"召开时间 {timezone.localtime(meeting.scheduled_at):%Y-%m-%d %H:%M}"
                            if meeting.scheduled_at else "召开时间待定")
                    outline.add(Heading("会议安排", label), title, route,
                                detail=f"{when} · 汇报周期 {meeting.start_date} 至 {meeting.end_date}")
                elif key in ("reports", "conclusions"):
                    pid, project, meeting = sources[key, pk]
                    outline.add(Heading(project, label, pid), meeting if key == "reports" else title, route,
                                detail=meeting if key == "conclusions" else "")
                elif key == "milestones":
                    if pk in stages:
                        continue
                    stage = sources[key, pk]
                    late = bool(stage.end_date and stage.end_date < today)
                    outline.add(Heading(row["subtitle"], label, stage.project_id), title, route,
                                due=stage.end_date.isoformat() if stage.end_date else "", status="未完成",
                                urgent=late, flags=["已逾期"] if late else [], section="risks" if late else "plans")
                else:
                    outline.add(Heading(title, "项目风险", pk), row["subtitle"], route, urgent=True, section="risks")
                cite(doc, title, label, route)
    lines["overview"].append(
        f"我的未完成事项 {counts['pending']} 项，其中今天到期 {counts['today']} 项，已逾期 {counts['overdue']} 项。"
        f"待参加会议 {counts['meetings']} 场，待交汇报 {counts['reports']} 份，待处理结论 {counts['conclusions']} 条。"
    )


def dashboard_facts(doc, user, lines, outline):
    data = analytics.dashboard(user, include_trend=False)
    doc["warnings"].extend(data["warnings"])
    labels = {"normal": "正常", "attention": "关注", "risk": "风险", "severe": "严重"}
    for key, label in labels.items():
        metric(doc, key, label, data["health"][key])
    lines["overview"].append("，".join(f"{label}项目 {data['health'][key]} 个" for key, label in labels.items()) + "。")
    for row in data["projects"]:
        route = f"/projects/{row['id']}"
        cite(doc, row["name"], "项目健康", route)
        urgent = row["health"] in ("risk", "severe")
        outline.add(Heading(row["name"], "项目健康", row["id"]), f"待办完成 {row['done']}/{row['total']}", route,
                    status=labels[row["health"]], detail="\n".join(row["health_reasons"]),
                    section="risks" if row["health_reasons"] else "results", urgent=urgent)
    for item in data["repeated_incidents"]:
        outline.add(Heading("跨项目分析", "重复故障"), item["title"], "/projects?tab=analytics",
                    detail="、".join(p["name"] for p in item["projects"]), status=f"{item['count']} 次",
                    section="risks", urgent=True)
    for row in data["load"]:
        outline.add(Heading("跨项目分析", "成员在办工作"), row["name"], "/projects?tab=analytics",
                    detail=f"未完成 {row['open']} 项，逾期 {row['overdue']} 项，阻塞 {row['blocked']} 项")
    return data["projects"]


def screen_totals(doc, lines, rows):
    """Count the same unified work items as the screen, never report or event headings."""
    today = timezone.localdate()
    pending = [row for row in rows if row["status"] != "done"]
    late = sum(bool(row.get("overdue")) for row in pending)
    blocked = sum(bool((row.get("block_reason") or "").strip()) for row in pending)
    soon = sum(not row.get("overdue") and due_soon(row, today) for row in pending)
    fixes = [row for row in rows if row.get("item_kind", "todo") != "todo"]
    open_short = sum(row["status"] != "done" and row["plan"] == "short" for row in fixes)
    open_long = sum(row["status"] != "done" and row["plan"] == "long" for row in fixes)
    for key, label, count in (
        ("total", "待办总数", len(rows)), ("completed", "已完成", len(rows) - len(pending)),
        ("open", "未完成", len(pending)), ("late", "逾期", late), ("blocked", "阻塞", blocked),
        ("due_soon", "今起三天内到期", soon), ("short_open", "待完成短期整改", open_short),
        ("long_open", "待完成长期整改", open_long),
    ):
        metric(doc, key, label, count)
    lines["overview"].append(
        f"待办 {len(rows)} 项，未完成 {len(pending)} 项，其中逾期 {late} 项、阻塞 {blocked} 项、临期 {soon} 项。"
        + (f"整改尚有短期 {open_short} 项、长期 {open_long} 项。" if fixes else "")
    )
    # Member names and exact workloads stay on the local screen.
    loads = Counter(row.get("assignee_name") or row.get("assignee") for row in pending)
    for idx, (name, count) in enumerate(loads.most_common(5)):
        if name:
            metric(doc, f"load_{idx}", f"{name} · 在办", count)


def meeting_screen_facts(doc, projects, detail, route, lines, outline, reviews=None, overall=None):
    """Use only the selected agenda/snapshot. A shared remediation has one task ID."""
    today = timezone.localdate()
    reference = detail["end_date"] if detail["status"] == "ended" else today.isoformat()
    rows, fixes = [], {}
    by_project = defaultdict(list)
    for project in projects:
        pid, name = project["id"], project["name"]
        url = f"{route}?view=reporter&p={pid}"
        if project.get("risk") and project["risk"] != project["report"].get("risk"):
            outline.add(Heading(name, "项目风险", pid), project["risk"], url, section="risks", urgent=True)
        rows.extend(project.get("todos", []))
        by_project[pid].extend(project.get("todos", []))
        for event in project.get("meeting_events", []):
            for task in event.get("tasks", []):
                due = task.get("due_date")
                row = fixes.setdefault(task["id"], {
                    **task, "status": "done" if task["done"] else "open", "end_date": due,
                    "overdue": bool(not task["done"] and due and due < reference),
                    "item_kind": task["plan"] + "_remediation", "event_title": event["title"],
                    "event_id": event["id"], "milestone_id": None, "project_id": pid,
                    "project_name": name, "project_ids": [], "project_names": [],
                })
                if pid not in row["project_ids"]:
                    row["project_ids"].append(pid)
                    row["project_names"].append(name)
                    by_project[pid].append(row)
    for row in fixes.values():
        url = f"{route}?view=reporter&p={row['project_id']}"
        outline.add(task_heading(row), row["title"], url, **task_fields(row, today))
    # Count project risk on this meeting's records, not live all-project analytics.
    flagged = 0
    for project in projects:
        pending = [row for row in by_project[project["id"]] if row["status"] != "done"]
        at_risk = any(row.get("overdue") or row.get("block_reason") or due_soon(row, today) for row in pending)
        delayed = any(ms.get("end_date") and ms["end_date"] < today.isoformat() and
                      (ms.get("stats") or {}).get("open") for ms in project.get("milestones", []))
        if (project.get("archived_at") or project.get("status") in ("paused", "completed")) and not any(
                row.get("overdue") or row.get("block_reason") for row in pending):
            continue
        if (at_risk or delayed or (project.get("risk") or "").strip() or
                (project.get("end_date") and project["end_date"] < today.isoformat()) or
                (project.get("days_since_update") or 0) >= 14):
            flagged += 1
    metric(doc, "projects", "项目总数", len(projects))
    metric(doc, "risk_projects", "风险项目", flagged)
    lines["overview"].append(f"共 {len(projects)} 个项目，{flagged} 个需关注。")
    screen_totals(doc, lines, [*rows, *fixes.values()])
    if reviews is not None:
        names = {p["id"]: p["name"] for p in projects}
        tasks = [{**t, "project_id": p["id"]} for p in projects for t in p.get("todos", [])]
        live_reviews(reviews, names, [*tasks, *fixes.values()], "会议范围完成度", overall=overall)
        for p in projects:
            review = reviews[p["id"]]
            report = p["report"]
            review.add("进展", report.get("progress"))
            review.add("风险", report.get("risk") or p.get("risk"))
            review.add("后续", report.get("plans"))


def meeting_outline(doc, projects, detail, route, lines, outline, reviews=None, overall=None):
    conclusion = doc["scene"] == "conclusion"
    today = timezone.localdate()
    previous = {(str(t.get("project_id")), str(t.get("id"))): t
                for t in detail.get("review", {}).get("items", [])}
    recorded = linked_count = 0
    actions = []
    for project in projects:
        pid, name, report = project["id"], project["name"], project["report"]
        url = f"{route}?view=reporter&p={pid}"
        cite(doc, name, "会议汇报", url)
        linked = report.get("conclusion_tasks", []) if conclusion else []
        if report.get("conclusion"):
            recorded += 1
            actions.append(f"【{name}】\n" + report["conclusion"])
            outline.add(Heading(name, "已记录结论", pid), report["conclusion"], url, section="plans")
        linked_ids = set()
        for task in linked:
            linked_count += 1
            fields = task_fields(task, today)
            fields["section"] = "plans"
            if task["status"] != "deleted":
                if not fields["owner"]:
                    fields["flags"].append("负责人待确认")
                if not fields["due"]:
                    fields["flags"].append("期限待确认")
            linked_ids.add((task["item_kind"], str(task["id"])))
            if task["item_kind"] == "todo" and previous.pop((str(pid), str(task["id"])), None):
                fields["flags"].append("上期遗留")
            outline.add(Heading(name, "关联行动项", pid), task["title"], url, **fields)
            actions.append(f"【{name}】\n" + " ｜ ".join((
                "关联行动项", task["title"], fields["status"], fields["owner"] or "负责人待确认",
                "截止 " + fields["due"] if fields["due"] else "期限待确认",
            )))
        for key, label, section in (("progress", "汇报进展", "results"), ("risk", "汇报风险", "risks"),
                                    ("plans", "汇报计划", "plans")):
            if report.get(key):
                outline.add(Heading(name, "项目汇报", pid), label, url, detail=report[key],
                            section=section, urgent=key == "risk")
        stages = {str(stage["id"]): stage["title"] for stage in project.get("milestones", [])}
        for task in project.get("todos", []):
            if ("todo", str(task["id"])) in linked_ids:
                continue
            stage_id = task.get("milestone_id")
            stage = stages.get(str(stage_id), "项目待办")
            extra = ["普通待办（非会议决议）"] if conclusion else []
            if previous.pop((str(pid), str(task["id"])), None):
                extra.append("上期遗留")
            fields = task_fields(task, today, extra)
            if conclusion and fields["section"] == "plans":
                fields["section"] = "results"
            outline.add(Heading(name, stage, pid, stage_id), task["title"], url, **fields)
        for event in project.get("meeting_events", []):
            outline.add(Heading(name, "会议事件", pid), event["title"], url,
                        status=f"整改完成 {event['done']}/{event['total']}",
                        detail="、".join(event.get("reasons", [])), urgent=bool(event.get("overdue")))
        for (project_id, _), task in previous.items():
            if project_id == str(pid):
                outline.add(Heading(name, "上期遗留", pid), task["title"], url,
                            status=meetings.status_name(task["current_status"]),
                            flags=["普通待办（非会议决议）"] if conclusion else [])
        if (pid, name) not in outline.projects:
            outline.add(Heading(name, "会议议题", pid), "尚无汇报内容", url)
    if doc["scene"] == "screen":
        meeting_screen_facts(doc, projects, detail, route, lines, outline, reviews, overall)
    elif conclusion:
        doc["confirmed_actions"] = actions
        lines["overview"].append(f"已记录结论 {recorded} 条，关联行动项 {linked_count} 项。普通待办不计入决议。")
    else:
        lines["overview"].append(f"共 {len(projects)} 个议题，{sum(bool(p['report'].get('risk')) for p in projects)} 个项目提交了风险信息。")
