"""Operational answers based on the same records as the desktop reports."""
from collections import defaultdict
from datetime import date, timedelta
from functools import partial
from urllib.parse import urlencode

from django.db.models import Q
from django.utils import timezone

from .analytics import dashboard, source_key
from .assistant import _add_citation, _clip, _display_name, _todo_route
from .conclusion_links import execution_rows
from .http import local_date_bounds
from .knowledge import handover_data
from .models import Meeting, Project, ProjectSummary, WorkHistory
from .quarterly_data import active_fact, latest_tasks
from .work_items import ARCHIVED, KIND_LABELS, due_soon, items_for


def report_topic(question):
    if "交接" in question and any(word in question for word in ("材料", "资料", "生成", "整理", "清单")):
        return "handover"
    if "上周" in question and any(word in question for word in ("会议", "例会", "周会")):
        if any(word in question for word in ("未完", "没完", "工作", "任务", "结论", "跟进", "执行")):
            return "previous"
    if "本周" in question and any(word in question for word in ("周报", "汇报", "会议材料", "例会材料")):
        return "weekly"
    if "整改" in question and "逾期" in question and "提醒" not in question:
        return "remediation"
    if "重复" in question and any(word in question for word in ("故障", "事件", "告警")):
        return "repeated"
    if any(word in question for word in ("负载", "工作量", "任务量", "工作强度", "工作负荷", "任务负荷")) and any(
        word in question for word in ("成员", "人员", "谁", "跟进人", "团队")
    ):
        return "load"
    if "项目" in question and any(word in question for word in ("未更新", "没有更新", "没更新", "无更新")):
        return "stale"
    if "项目" in question and any(word in question for word in ("重点关注", "需要关注", "风险项目", "健康度")):
        return "health"
    return ""


def project_link(cite, project, subtitle):
    cite(ctype="project", title=project["name"], subtitle=subtitle, route=f"/projects/{project['id']}")


def dashboard_report(user, topic, cite):
    stats = dashboard(user)
    if topic != "load":
        cite(ctype="project", title="OPS 大屏", subtitle="查看项目健康与任务分布", route="/screen")
    if topic == "load":
        rows = [row for row in stats["load"] if row["open"]]
        rows.sort(key=lambda row: (-row["open"], -row["overdue"], row["assignee"]))
        lines = [f"在办项目中有 {len(rows)} 位成员持有未完成事项，按数量从高到低列出前 10 位。"]
        for row in rows[:10]:
            lines.append(f"- {row['name']}　未完 {row['open']} 项，逾期 {row['overdue']} 项，阻塞 {row['blocked']} 项")
        cite(ctype="todo", title="跟进人负载", subtitle="在办项目的普通待办和整改任务", route="/screen")
    elif topic == "stale":
        rows = stats["stale_projects"]
        lines = [f"截至 {stats['as_of']}，有 {len(rows)} 个在办项目连续 14 天或更久未更新。"]
        for row in rows[:8]:
            age = f"{row['days_since_update']} 天未更新"
            lines.append(f"- {row['name']}　{age}")
            project_link(cite, row, age)
    elif topic == "repeated":
        rows = stats["repeated_incidents"]
        lines = [f"本月截至 {stats['as_of']}，有 {len(rows)} 组重复故障。多个项目收录的同一事件只计一次。"]
        for row in rows[:8]:
            names = "、".join(project["name"] for project in row["projects"])
            lines.append(f"- {_clip(row['title'], 80)}　{row['count']} 起（{names}）")
            for project in row["projects"]:
                cite(ctype="event", title=project["name"], subtitle=row["title"],
                     route=f"/projects/{project['id']}?tab=events")
    else:
        levels = {"severe": "严重", "risk": "风险", "attention": "关注", "normal": "正常"}
        rows = [row for row in stats["projects"] if row["health"] != "normal"]
        rows.sort(key=lambda row: (list(levels).index(row["health"]), -row["overdue"], row["id"]))
        lines = [f"截至 {stats['as_of']}，有 {len(rows)} 个在办项目需要关注。"]
        for row in rows[:8]:
            level = levels[row["health"]]
            reasons = "、".join(row["health_reasons"])
            lines.append(f"- 【{level}】{row['name']}　{reasons}")
            project_link(cite, row, reasons)
    return lines


def task_link(cite, row):
    if row["item_kind"] == "todo":
        cite(ctype="todo", title=row["title"], subtitle=row["project_name"],
             route=_todo_route(row["project_id"], row["milestone_id"], row["id"]))
    else:
        cite(ctype="event", title=row["title"], subtitle=row["project_name"],
             route=f"/projects/{row['project_id']}?tab=events&event={row['event_id']}")


def task_label(row):
    owner = row["assignee_name"] or row["assignee"]
    return f"[{row['project_name']} · {KIND_LABELS[row['item_kind']]}] {_clip(row['title'], 80)}（{owner}）"


def open_tasks(rows):
    return sorted((row for row in rows if row["status"] != "done"),
                  key=lambda row: (row["end_date"] or "9999-12-31", row["id"]))


def task_details(row, today):
    details = []
    if row["end_date"]:
        details.append(f"截止 {row['end_date']}")
    if row["overdue"]:
        days = (today - date.fromisoformat(row["end_date"])).days
        details.append(f"逾期 {days} 天")
    if row["block_reason"]:
        details.append("阻塞　" + _clip(row["block_reason"], 60))
    if row["jira_key"]:
        details.append(f"Jira {row['jira_key']}")
    return "，".join(details) or "未设截止日期"


def work_list_link(cite, query):
    route = "/todos" if query == {"scope": "mine"} else "/todos?" + urlencode(query)
    cite(ctype="todo", title="待办中心", subtitle="查看普通待办与整改任务", route=route)


def task_refs(rows):
    return [[row["item_kind"], row["id"], row["project_id"]] for row in rows]


def personal_report(user, question, rows, today, cite, project, query, focus=None):
    pending = open_tasks(rows)
    ordinary = sum(row["item_kind"] == "todo" for row in pending)
    flags = {
        "逾期": lambda row: row["overdue"],
        "阻塞": lambda row: bool(row["block_reason"]),
        "jira": lambda row: row["can_create_jira"] and not row["jira_key"] and row["sync_state"] == "unlinked",
        "临期": lambda row: due_soon(row, today),
        "今天": lambda row: row["end_date"] == today.isoformat(),
    }
    phrase = question.lower().replace("即将到期", "临期")
    selected = [word for word in flags if word in phrase]
    if len(selected) > 1 and "今天" in selected and "今天到期" not in phrase:
        selected.remove("今天")
    # The list supports a single quick filter. Do not narrow a union to only one of its parts.
    filters = {"逾期": "overdue", "阻塞": "blocked", "今天": "today", "临期": "due_soon"}
    if len(selected) == 1 and selected[0] in filters:
        query["filter"] = filters[selected[0]]
    work_list_link(cite, query)
    shown = [row for row in pending if not selected or any(flags[word](row) for word in selected)]
    if focus is not None and shown:
        focus.update(tool="mine", project=project.pk if project else None, tasks=task_refs(shown[:8]), mine=True)
    scope = f"在「{project.name}」的" if project else "的在办项目"
    lines = [
        f"「{_display_name(user)}」{scope}未完成事项共 {len(pending)} 项，"
        f"普通待办 {ordinary} 项、事件整改待办 {len(pending) - ordinary} 项。",
        f"逾期 {sum(row['overdue'] for row in pending)} 项，阻塞 {sum(bool(row['block_reason']) for row in pending)} 项，"
        f"待转 Jira {sum(flags['jira'](row) for row in pending)} 项。",
    ]
    if not shown:
        lines.append("未找到符合条件的未完成事项。")
    for row in shown[:8]:
        lines.append(f"- {task_label(row)}　{task_details(row, today)}")
        task_link(cite, row)
    return lines


def overdue_remediations(rows, cite, today, scope, query, *, focus=None):
    overdue = [row for row in open_tasks(rows) if row["item_kind"] != "todo" and row["overdue"]]
    if focus is not None:
        focus["count"] = len(overdue)
    short = sum(row["item_kind"] == "short_remediation" for row in overdue)
    lines = [f"截至 {today}，{scope}共有 {len(overdue)} 项逾期整改，其中短期 {short} 项、长期 {len(overdue) - short} 项。"]
    for kind in ("short_remediation", "long_remediation"):
        filters = {**query, "kind": kind, "filter": "overdue"}
        cite(ctype="todo", title="逾期" + KIND_LABELS[kind], subtitle=scope, route="/todos?" + urlencode(filters))
    for row in overdue[:8]:
        days = (today - date.fromisoformat(row["end_date"])).days
        lines.append(f"- {task_label(row)}　截止 {row['end_date']}，已逾期 {days} 天")
        task_link(cite, row)
    return lines


def last_week_report(today, cite):
    monday = today - timedelta(days=today.weekday())
    start, end = monday - timedelta(days=7), monday - timedelta(days=1)
    begin, until = local_date_bounds(start, end)
    meetings = Meeting.objects.filter(
        Q(scheduled_at__gte=begin, scheduled_at__lt=until)
        | Q(scheduled_at__isnull=True, ended_at__gte=begin, ended_at__lt=until)
        | Q(scheduled_at__isnull=True, ended_at__isnull=True, end_date__range=(start, end)),
        voided_at__isnull=True, status="ended",
    ).order_by("pk")
    pending = {}
    unlinked = 0
    missing = 0
    for meeting in meetings:
        projects = meeting.snapshot.get("projects") if isinstance(meeting.snapshot, dict) else None
        if not isinstance(projects, list):
            missing += 1
            continue
        conclusions = {
            str(row.get("id")) for row in projects
            if isinstance(row, dict) and isinstance(row.get("report"), dict)
            and str(row["report"].get("conclusion") or "").strip()
        }
        links = execution_rows(meeting)
        linked = {str(item["project_id"]) for item in links if item["status"] != "deleted"}
        unlinked += len(conclusions - linked)
        for row in links:
            if row["status"] not in ("open", "doing"):
                continue
            pending.setdefault(source_key(row), (meeting, row))
    lines = [f"上周（{start} 至 {end}）共 {len(meetings)} 场已结束会议，可核实的关联工作中当前还有 {len(pending)} 项未完成。"]
    if missing:
        lines.append(f"其中 {missing} 场会议缺少正式快照，无法核实当时的结论。")
    for meeting, row in list(pending.values())[:8]:
        deadline = f"截止 {row['end_date']}" if row["end_date"] else "未设截止日期"
        if row["overdue"]:
            deadline += f"，已逾期 {-row['remaining_days']} 天"
        lines.append(f"- {task_label(row)}　{deadline}。会议结论　{_clip(row['conclusion'], 80)}")
        title = meeting.snapshot.get("title") or meeting.title
        cite(ctype="meeting", title=title, subtitle="会议结论与执行情况", route=f"/meetings/{meeting.pk}")
    if unlinked:
        lines.append(f"另有 {unlinked} 条结论缺少有效关联任务，执行情况待核实。")
    cite(ctype="meeting", title="会议中心", subtitle="核对上周会议", route="/meetings")
    return lines


def delivery_links(facts, completed, now):
    """Keep the current drill-down local to a project which had the incident when work finished."""
    sources = {fact.snapshot["source"] for fact in facts if fact.kind == "fix"}
    if not sources:
        return {}
    projects = {pid for fact in facts if fact.kind == "fix"
                for pid in completed[(fact.kind, fact.record_id)]["project_ids"]}
    names = dict(Project.objects.filter(pk__in=projects).values_list("pk", "name"))
    timelines = defaultdict(lambda: defaultdict(list))
    links = WorkHistory.objects.filter(
        kind="event", snapshot__source__in=sources, project_id__in=projects, at__lte=now,
    ).order_by("at", "pk")
    for link in links:
        timelines[link.snapshot["source"]][link.record_id].append(link)
    result = {}
    for fact in facts:
        if fact.kind != "fix":
            continue
        row = completed[(fact.kind, fact.record_id)]
        original = {fact.snapshot.get("origin")}
        current = {}
        for event_id, history in timelines[fact.snapshot["source"]].items():
            then = active_fact(history, fact.at)
            if then:
                original.add(then.project_id)
            latest = active_fact(history, now)
            if latest:
                current[latest.project_id] = event_id
        # Prefer the same local project as the task center when it had the incident at completion.
        for pid in [row["project_id"], *row["project_ids"]]:
            if pid in original and pid in current and pid in names:
                result[fact.record_id] = {"project_id": pid, "project_name": names[pid], "event_id": current[pid]}
                break
    return result


def weekly_deliveries(rows, begin, now, owner):
    """A later edit or reassignment of a completed item is not another delivery."""
    completed = {source_key(row): row for row in rows if row["status"] == "done"}
    if not completed:
        return []
    recent = WorkHistory.objects.filter(kind__in=("todo", "fix"), at__gte=begin, at__lte=now)
    candidates = completed.keys() & set(recent.values_list("kind", "record_id"))
    if not candidates:
        return []
    condition = Q(kind="todo", record_id__in=[pk for kind, pk in candidates if kind == "todo"])
    condition |= Q(kind="fix", record_id__in=[pk for kind, pk in candidates if kind == "fix"])
    changes = WorkHistory.objects.filter(condition, at__lte=now)
    facts = [
        fact for fact in latest_tasks(changes)
        if fact.at >= begin and fact.snapshot.get("done") and not fact.snapshot.get("unknown_completion")
        and (not owner or fact.person_id == owner.pk)
    ]
    links = delivery_links(facts, completed, now)
    deliveries = []
    for fact in facts:
        row = completed[(fact.kind, fact.record_id)]
        snapshot = fact.snapshot
        if fact.kind == "fix":
            if fact.record_id not in links or snapshot.get("plan") not in ("short", "long"):
                continue
            row = {**row, **links[fact.record_id], "item_kind": snapshot["plan"] + "_remediation"}
        elif row["project_id"] != fact.project_id:
            continue
        deliveries.append({**row, "title": snapshot["title"], "assignee_name": snapshot["owner"],
                           "day": timezone.localdate(fact.at)})
    return sorted(deliveries, key=lambda row: (row["day"], row["id"]), reverse=True)


def weekly_report(rows, project, today, now, cite, owner):
    start = today - timedelta(days=today.weekday())
    begin, _ = local_date_bounds(start, today)
    done = weekly_deliveries(rows, begin, now, owner)
    todos = sum(row["item_kind"] == "todo" for row in done)
    pending = open_tasks(row for row in rows if not owner or row["assignee"] == owner.username)
    risks = [row for row in pending if row["overdue"] or row["block_reason"]]
    soon = (today + timedelta(days=3)).isoformat()
    upcoming = [row for row in pending if due_soon(row, today)]
    scope = project.name if project else "在办项目"
    if owner:
        scope += " · " + _display_name(owner)
    lines = [
        f"本周 OPS 会议汇报材料（{start} 至 {today} · {scope}）",
        f"本周交付　可核实完成普通待办 {todos} 项、整改 {len(done) - todos} 项。",
    ]
    for row in done[:4]:
        lines.append(f"- {row['day']}　{task_label(row)}")
        task_link(cite, row)
    summaries = ProjectSummary.objects.filter(
        project__in=Project.objects.exclude(ARCHIVED),
        start_date__lte=today, end_date__gte=start,
    ).select_related("project").exclude(progress="").order_by("-end_date", "-pk")
    if owner:
        summaries = summaries.none()
    elif project:
        summaries = summaries.filter(project=project)
    for summary in summaries[:3]:
        lines.append(f"- [{summary.project.name}] 周期进展（{summary.start_date} 至 {summary.end_date}）　"
                     + _clip(summary.progress, 130))
        cite(ctype="summary", title=summary.project.name, subtitle="项目周期总结",
             route=f"/projects/{summary.project_id}?tab=summaries")
    lines.append(f"重点风险　当前未完成 {len(pending)} 项，其中逾期或阻塞共 {len(risks)} 项。")
    for row in risks[:4]:
        reason = []
        if row["overdue"]:
            reason.append(f"{row['end_date']} 到期")
        if row["block_reason"]:
            reason.append(_clip(row["block_reason"], 80))
        lines.append(f"- {task_label(row)}　{'，'.join(reason)}")
        task_link(cite, row)
    lines.append(f"后续安排　今天至 {soon} 到期 {len(upcoming)} 项。")
    for row in upcoming[:4]:
        lines.append(f"- {row['end_date']}　{task_label(row)}")
        task_link(cite, row)
    if WorkHistory.objects.filter(kind="coverage", at__gt=begin).exists():
        lines.append("部分历史记录只能核实到最近一次变更，缺失完成依据的事项未计入交付。")
    return lines


def handover_report(project, user, today, cite):
    if not project:
        cite(ctype="project", title="项目管理", subtitle="选择要交接的项目", route="/projects")
        return ["请给出项目全名，或打开对应项目后再生成交接材料。"]
    data = handover_data(project, user)
    lines = [
        f"项目交接材料 · {project.name}",
        f"汇报人　{data['reporter']}　跟进人　{'、'.join(data['followers']) or '暂未分配'}",
        f"当前风险　{_clip(data['risk'], 200) or '暂未填写'}",
        f"交接资料　{data['counts']['notes']} 条经验、{data['counts']['attachments']} 份附件，交接必读优先。",
    ]
    cite(ctype="project", title=project.name, subtitle="项目与交接资料", route=f"/projects/{project.pk}?tab=board")
    archived = bool(project.archived_at or project.status in ("paused", "completed"))
    pending = open_tasks(items_for(user, scope="all", archived=archived, project_id=project.pk))
    pending.sort(key=lambda row: not (row["overdue"] or row["block_reason"]))
    lines.append(f"待跟进工作　未完成 {len(pending)} 项，逾期或阻塞优先。")
    for row in pending[:3]:
        lines.append(f"- {task_label(row)}　{task_details(row, today)}")
        task_link(cite, row)
    for note in data["items"][:5]:
        lines.append(f"- {note['title']}　{_clip(note['content'], 180)}")
        if note["attachments"]:
            lines.append("附件　" + "、".join(item["filename"] for item in note["attachments"][:5]))
        if note["jira_keys"]:
            lines.append("关联工单　" + "、".join(note["jira_keys"]))
        cite(ctype="note", title=note["title"], subtitle=project.name,
             route=f"/projects/{project.pk}?tab=board&noteId={note['id']}")
    return lines


def answer(topic, user, question, project, *, focus=None):
    citations = []
    cite = partial(_add_citation, citations, set(), user)
    now = timezone.now()
    today = timezone.localdate(now)
    if topic == "handover":
        lines = handover_report(project, user, today, cite)
    elif topic == "previous":
        lines = last_week_report(today, cite)
    elif topic in ("personal", "weekly", "remediation"):
        mine = topic == "personal" or any(term in question for term in ("我的", "我负责", "我有哪些", "我跟进"))
        # Weekly delivery attribution needs the owner at completion, regardless of later transfers.
        scope = "mine" if mine and topic != "weekly" else "all"
        rows = items_for(user, scope=scope, project_id=project.pk if project else None)
        query = {"scope": "mine" if mine else "all"}
        if project:
            query["project_id"] = project.pk
        if topic == "remediation":
            label = project.name if project else "在办项目"
            if mine:
                label += f"中由{_display_name(user)}跟进的工作"
            lines = overdue_remediations(rows, cite, today, label, query, focus=focus)
            return "\n".join(lines), citations
        if topic == "weekly":
            query["filter"] = "all"
            work_list_link(cite, query)
            lines = weekly_report(rows, project, today, now, cite, user if mine else None)
        else:
            lines = personal_report(user, question, rows, today, cite, project, query, focus)
    else:
        lines = dashboard_report(user, topic, cite)
    return "\n".join(lines), citations
