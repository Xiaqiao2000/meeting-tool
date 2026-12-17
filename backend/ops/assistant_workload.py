"""Read-only project and workload questions. Counts come from the unified work list."""
import re
from collections import defaultdict
from datetime import date, timedelta
from functools import partial
from urllib.parse import urlencode

from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from .assistant import PROJECT_STATUS_LABELS, _add_citation, _clip, _display_name, sanitize_text
from .assistant_reports import task_details, task_link, task_refs
from .http import integer, local_date_bounds, require
from .models import Milestone, Project, ProjectEvent, ProjectSummary
from .work_history import event_key
from .work_items import ARCHIVED, KIND_LABELS, date_range, due_soon, items_for, matches
from .writing_projects import rate

ACROSS_PROJECTS = re.compile(r"全部项目|所有项目|全体项目|全站|全局|跨项目|各个?项目|所有的项目|全部的项目|全公司|全部的?在办项目|所有的?在办项目|全部的?归档项目|所有的?归档项目")
_LOAD = re.compile(r"工作(?:强度|量|负荷|负载|饱和度)|任务(?:强度|量|负荷|负载|饱和度)|待办量|忙不忙|有多忙|忙吗|手[头上].{0,4}活")
_TASK = re.compile(r"任务|待办|事项|工作量|未完成|逾期|阻塞|临期|到期|整改|排期|完成了|完成多少|做了多少")
_DATE = re.compile(r"(?<!\d)(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})[日号]?(?!\d)")
_PERIOD = re.compile(r"今天|今日|昨天|昨日|明天|[上本这下](?:个)?(?:周|星期|月|季度)|去年|今年|明年|"
                     r"(?:最近|近|过去)(?:\d+|一|七|两|三十)(?:天|周)|\d{4}年\d{1,2}月|"
                     r"(?:\d{4}年?)?第?[一二三四1-4]季度|(?:\d{4}年?)?[qQ][1-4]|\d{4}年")
_LABELS = {"period": "排期相交", "due": "截止日期", "created": "创建日期", "completed": "完成日期"}


def intent(question):
    q = re.sub(r"\s+", "", question)
    if re.search(r"什么是|是什么意思|如何(?:提高|降低|减少|修改|设置|管理)|怎么(?:提高|降低|减少|修改|设置|管理)|"
                 r"教程|举例|范文|模板|写一|开场白|提醒设置|配置|如何操作|怎么操作|使用手册|(?:怎么|如何)(?:查|看|创建|新建|添加|导|删除)|代码|脚本", q):
        return ""
    # "帮我查所有项目" asks for the portfolio, not the requester's assignments.
    subject = re.sub(r"(?:帮|给|替|为)我(?!的)|我(?:想|要|想要)(?:看|查|了解|知道)", "", q)
    personal = bool(re.search(r"我(?!们)|本人|个人|自己", subject))
    if re.search(r"团队|成员|谁的|哪些人|所有人|员工|其他人", subject) and _LOAD.search(q):
        return ""
    if re.search(r"我的项目(?:列表|清单|有哪些|进展|总览|[？?]?$)|我(?:参与|汇报|跟进|负责)的(?:所有|全部)?项目(?:有|[？?]?$)", subject):
        return "involved"
    if ACROSS_PROJECTS.search(q) and not re.search(r"重复|知识库|留言|会议|经验|附件|故障率", q):
        if "里程碑" in q and not _TASK.search(q):
            return "milestones"
        if re.search(r"事件|故障", q) and not re.search(r"待办|整改|任务", q):
            return "events"
    if _LOAD.search(q) and (personal or re.fullmatch(
            r"(?:请)?(?:帮我)?(?:分析|评估|查|看)?(?:一下|下)?(?:当前|最近|本周|本月)?(?:工作|任务)(?:强度|量|负荷|负载)[？?]?", q)):
        return "mine"
    if re.search(r"周报|汇报材料|会议|例会|纪要|留言|经验|知识库|附件|事件(?!整改)|故障|交接|草稿|季报|健康度|未更新|没有更新|没更新|提醒|导出|导入|[Jj][Ii][Rr][Aa]", q):
        return ""
    if personal and (_TASK.search(q) and (_DATE.search(q) or _PERIOD.search(q) or ACROSS_PROJECTS.search(q))
                     or re.search(r"(?:未完成|完成了|完成多少|做了多少|多少(?:个|项)?(?:任务|待办)|有哪些排期)", q)):
        return "mine"
    cross = ACROSS_PROJECTS.search(q) and re.search(r"项目|任务|待办|逾期|临期|阻塞|整改|工作量", q)
    if cross or re.search(r"项目(?:总览|概况一览|清单|列表|一共有|总数)|有哪些项目|多少个?项目|"
                          r"(?:在办|已归档|归档)项目(?:有哪些|清单|列表|[？?]?$)|"
                          r"哪些项目.{0,8}(?:逾期|阻塞|待办|在办|已归档)|(?:所有|全部|全量)(?:的)?(?:待办|任务)", q):
        if _TASK.search(q) and not re.search(r"哪些项目|按项目|逐项目|项目分布", q):
            return "tasks"
        return "projects"
    return ""


def parse_filters(filters):
    allowed = {"project_id", "archived", "date_by", "date_from", "date_to"}
    require(isinstance(filters, dict) and filters.keys() <= allowed, "仅可传入当前待办项目、归档和日期筛选")
    if "project_id" in filters:
        integer(filters["project_id"], "todo_filters.project_id")
    require(filters.get("archived", "0") in ("0", "1"), "待办归档筛选格式不正确")
    date_range(filters)
    return filters


def followup(question, history):
    """Reuse only the last site intent, never previous figures, task fields or model text."""
    q = re.sub(r"[\s?？。！!]", "", question).removeprefix("那").removesuffix("呢")
    if not (_PERIOD.fullmatch(q) or q in ("哪些逾期了", "逾期的", "阻塞的", "哪些阻塞了", "有哪些没完成")):
        return question
    last = next((m["content"] for m in reversed(history) if m["role"] == "user"
                 and not _PERIOD.fullmatch(m["content"].strip(" ？?呢。").removeprefix("那"))), "")
    previous = intent(last)
    if previous:
        # Retain a named or focused project for a short date follow-up.
        if _PERIOD.fullmatch(q):
            return q + _PERIOD.sub("", _DATE.sub("", last))[:450]
        return last[:450] + q
    return question


def bounds(q, today):
    dates = _DATE.findall(q)
    if dates:
        if _PERIOD.search(_DATE.sub("", q)) or re.search(r"\d{4}[-/.]\d", _DATE.sub("", q)):
            raise ValueError
        start, *rest = [date(int(y), int(m), int(d)) for y, m, d in dates]
        end = rest[0] if rest else start
        if len(rest) > 1 or start > end or start.year < 1000 or end == date.max:
            raise ValueError
        return start, end
    parts = _PERIOD.findall(q)
    if not parts:
        if re.search(r"\d{4}[-/.]\d|(?:近|过去)\d+|[0-9]+月[0-9]+[日号]", q):
            raise ValueError
        return None
    if len(parts) != 1:
        raise ValueError
    word = parts[0].replace("个", "").replace("这", "本").replace("星期", "周")
    if word in ("今天", "今日", "昨天", "昨日", "明天"):
        day = today + timedelta(days={"昨": -1, "明": 1}.get(word[0], 0))
        return day, day
    if word.startswith(("近", "最近", "过去")):
        units = word.removeprefix("最近").removeprefix("近").removeprefix("过去")[:-1]
        count = int(units) if units.isdecimal() else {"一": 1, "七": 7, "两": 2, "三十": 30}[units]
        days = count * (7 if word.endswith("周") else 1)
        if not 1 <= days <= 3660:
            raise ValueError
        return today - timedelta(days=days - 1), today
    offset = {"上": -1, "去": -1, "下": 1, "明": 1}.get(word[0], 0)
    if word.endswith("周"):
        start = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
        return start, start + timedelta(days=6)
    quarter = re.fullmatch(r"(?:(\d{4})年?)?(?:第?([一二三四1-4])季度|[qQ]([1-4]))", word)
    if quarter:
        year, named, digit = quarter.groups()
        qnum = named or digit
        number = int(qnum) if qnum.isdecimal() else "一二三四".index(qnum) + 1
        word = f"{year or today.year}Q{number}"
    if word[0].isdigit():
        year = int(word[:4])
        if not 1000 <= year < 9999:
            raise ValueError
        if word.endswith("年"):
            return date(year, 1, 1), date(year, 12, 31)
        width = 1 if word.endswith("月") else 3
        month = int(word[5:-1]) if width == 1 else (int(word[-1]) - 1) * 3 + 1
        start = date(year, month, 1)
    else:
        width = 12 if word.endswith("年") else 3 if word.endswith("季度") else 1
        index = (today.month - 1) // width * width + width * offset
        start = date(today.year + index // 12, index % 12 + 1, 1)
    index = start.month - 1 + width
    return start, date(start.year + index // 12, index % 12 + 1, 1) - timedelta(days=1)


def work_window(q, today, filters):
    span = bounds(re.sub(r"\s+", "", q), today)
    if "未排期" in q or "无排期" in q:
        return "unscheduled", None, None
    if span:
        key = "period"
        if re.search(r"到期|截止|临期", q):
            key = "due"
        elif re.search(r"新建|创建|新增", q):
            key = "created"
        elif re.search(r"(?<![未没不])完成|做了多少", q):
            key = "completed"
        return key, *span
    if re.search(r"不限日期|全部时间|不限制时间", q):
        return "", None, None
    return date_range(filters)


def window_label(window):
    key, start, end = window
    if not key:
        return "不限日期"
    if key == "unscheduled":
        return "未排期"
    if start and end:
        span = str(start) if start == end else f"{start} 至 {end}"
    else:
        span = f"{start} 起" if start else f"至 {end}"
    return f"{_LABELS[key]} · {span}"


def spotlight(question):
    flags = [flag for word, flag in (("逾期", "overdue"), ("阻塞", "blocked"), ("临期", "due_soon"))
             if word in question]
    either = bool(re.search(r"(?:逾期|阻塞|临期|未完成|没完成)(?:的)?或(?:者)?(?:逾期|阻塞|临期|未完成|没完成)", question))
    if ("未完成" in question or "没完成" in question) and (either or not flags):
        flags.append("pending")
    return flags, either


def selected_rows(rows, flags, either, today):
    if not flags:
        return rows
    combine = any if either else all
    return [r for r in rows if combine(
        r["status"] == "done" if flag == "done" else matches(r, flag, today) for flag in flags
    )]


def counters(rows, today):
    pending = [r for r in rows if r["status"] != "done"]
    return (f"共 {len(rows)} 项，已完成 {len(rows) - len(pending)} 项，未完成 {len(pending)} 项。"
            f"逾期 {sum(r['overdue'] for r in pending)} 项，阻塞 {sum(bool(r['block_reason']) for r in pending)} 项，"
            f"今天至未来 3 天到期 {sum(due_soon(r, today) for r in pending)} 项。")


def task_stats(items):
    """Count matching tasks before display limits. Blocked and overdue can overlap."""
    by_kind = {"todo": 0, "remediation": 0}
    overdue_by_kind = dict(by_kind)
    by_status = {"pending": 0, "blocked": 0, "overdue": 0, "done": 0}
    for kind, done, block, late in items:
        by_kind[kind] += 1
        if done:
            by_status["done"] += 1
        else:
            by_status["pending"] += 1
            by_status["blocked"] += bool(block)
            if late:
                by_status["overdue"] += 1
                overdue_by_kind[kind] += 1
    return {"matched_total": sum(by_kind.values()), "by_status": by_status,
            "by_kind": by_kind, "overdue_by_kind": overdue_by_kind}


def project_lines(projects, rows, filtered, cite, focus, *, overall):
    grouped = defaultdict(list)
    for row in rows:
        for pid in set(row["project_ids"]):
            grouped[pid].append(row)
    ranking = []
    for project in projects:
        tasks = grouped[project.pk]
        pending = [r for r in tasks if r["status"] != "done"]
        overdue = sum(r["overdue"] for r in pending)
        blocked = sum(bool(r["block_reason"]) for r in pending)
        if filtered and not pending:
            continue
        ranking.append((overdue, blocked, len(pending), project))
    ranking.sort(key=lambda r: (-r[0], -r[1], -r[2], r[3].pk))
    focus["projects"] = [entry[3].pk for entry in ranking[:10]]
    focus["total"] = len(ranking)
    if not ranking:
        return ["没有符合条件的项目。"]
    lines = [f"匹配 {len(ranking)} 个项目，按逾期、阻塞和未完成数量排列。"]
    for overdue, blocked, pending, project in ranking[:10]:
        status = PROJECT_STATUS_LABELS.get(project.status, project.status)
        risk = f" · 风险 {_clip(project.risk, 60)}" if project.risk else ""
        total = len(grouped[project.pk])
        progress = rate(total - pending, total) + " · " if overall else ""
        lines.append(f"- {project.name}（{status}） · {progress}汇报人 {_display_name(project.reporter)} · "
                     f"未完成 {pending} 项，逾期 {overdue} 项，阻塞 {blocked} 项{risk}")
        if getattr(project, "latest_progress", ""):
            lines.append(f"  最近进展　{_clip(project.latest_progress, 96)}")
        cite(ctype="project", title=project.name, subtitle="查看项目进展与待办", route=f"/projects/{project.pk}")
    if len(ranking) > 10:
        lines.append("仅列前 10 个项目，完整名单可从项目管理查看。")
    return lines


def records(result, cite, projects, topic, window):
    """Return only the fields displayed by the project event or milestone list."""
    _, start, end = window
    events = topic == "events"
    label = "生产事件" if events else "里程碑"
    cite(ctype="project", title="项目管理", subtitle="查看项目与" + label, route="/projects")
    if events:
        query = ProjectEvent.objects.filter(project__in=projects, project__group__kind="events")
        if start and end:
            left, right = local_date_bounds(start, end)
            query = query.filter(occurred_at__gte=left, occurred_at__lt=right)
        query = query.order_by(F("occurred_at").desc(nulls_last=True), "-pk").values(
            "id", "project_id", "project__name", "title", "occurred_at", "incident_id")
    else:
        query = Milestone.objects.filter(project__in=projects, deleted=False)
        if start and end:
            query = query.filter(Q(start_date__lte=end, end_date__gte=start)
                                 | Q(start_date=None, end_date__range=(start, end))
                                 | Q(end_date=None, start_date__range=(start, end)))
        query = query.order_by(F("end_date").asc(nulls_last=True), "pk").values(
            "id", "project_id", "project__name", "title", "start_date", "end_date")
    seen, lines = set(), []
    for row in query.iterator(chunk_size=500):
        pk, pid = row["id"], row["project_id"]
        key = event_key(row["incident_id"], pk) if events else pk
        if key in seen:
            continue
        seen.add(key)
        if len(lines) >= 8:
            continue
        if events:
            when = str(timezone.localdate(row["occurred_at"])) if row["occurred_at"] else "发生时间未填"
            route = f"/projects/{pid}?tab=events&event={pk}"
        else:
            when = f"{row['start_date'] or '未填'} 至 {row['end_date'] or '未填'}"
            route = f"/projects/{pid}?tab=milestones&ms={pk}"
        lines.append(f"- {row['project__name']} · {row['title']}（{when}）")
        cite(ctype="event" if events else "project", title=row["title"], subtitle=row["project__name"], route=route)
    span = f"{start} 至 {end}" if start and end else "不限日期"
    headline = f"{label} · {span}，共 {len(seen)} {'起' if events else '项'}。"
    if events:
        headline += "同一采集事件跨项目只算一次。"
    if len(seen) > 8:
        headline += "列出前 8 条。"
    result["answer"] = sanitize_text("\n".join([headline, *lines]))
    result["_total_matched"] = len(seen)
    result["_displayed_count"] = len(lines)
    result["_computed"] = True
    return result


def query_work_items(
    user,
    *,
    topic,
    question="",
    context=None,
    project=None,
    assignee=None,
    flags=None,
    either=None,
    done=None,
    kind=None,
    remediation=None,
    window=None,
    archived=None,
    with_summary=None,
    focused=False,
    include_stats=False,
):
    """Typed workload/project query engine. Eliminates string-concatenation round-trips."""
    context = context or {}
    today = timezone.localdate()
    mine = topic == "mine" and assignee is None
    portfolio = topic in ("projects", "involved")
    all_projects = bool(ACROSS_PROJECTS.search(question)) or (not mine and assignee is None)
    use_filters = not (portfolio or topic in ("events", "milestones") or ACROSS_PROJECTS.search(question) or project or assignee)
    filters = context.get("todo_filters", {}) if use_filters else {}
    if ACROSS_PROJECTS.search(question) and not focused:
        project = None
    elif not project and filters.get("project_id"):
        project = Project.objects.filter(pk=filters["project_id"]).only("name", "status", "archived_at").first()
        focused = True
    citations = []
    cite = partial(_add_citation, citations, set(), user)
    result = {
        "kind": "site", "mode": "offline", "fallback_notice": "", "citations": citations,
        "suggestions": ["本周我的工作量", "本月我完成了哪些待办？", "全部项目有哪些逾期任务？", "全部项目进展"],
    }
    if window is None:
        try:
            window = work_window(question.replace(project.name, "") if project else question, today, filters)
            if focused and not project:
                raise LookupError
        except (ValueError, LookupError) as exc:
            cite(ctype="todo", title="待办列表", subtitle="核对项目与日期筛选", route="/todos")
            result["answer"] = ("未找到当前有效项目，请重新选择项目。" if isinstance(exc, LookupError) else
                                "无法确认查询日期，请使用本周、上月、近 7 天，或按顺序填写起止日期，例如 2026-03-01 至 2026-03-31。")
            result["_computed"] = True
            return result
    elif focused and not project:
        cite(ctype="todo", title="待办列表", subtitle="核对项目与日期筛选", route="/todos")
        result["answer"] = "未找到当前有效项目，请重新选择项目。"
        result["_computed"] = True
        return result

    if archived is None:
        if project:
            archived = bool(project.archived_at or project.status in ("completed", "paused"))
        elif "在办" in question or "进行中项目" in question:
            archived = False
        elif "归档" in question and "含归档" not in question:
            archived = True
        else:
            archived = None if all_projects else filters.get("archived") == "1"
    scope = "mine" if mine else "team" if topic == "involved" else "all"
    projects = Project.objects.all()
    if project:
        projects = projects.filter(pk=project.pk)
    if archived is not None:
        projects = projects.filter(ARCHIVED) if archived else projects.exclude(ARCHIVED)
    if topic == "involved":
        projects = projects.filter(Q(reporter=user) | Q(followers=user)).distinct()
    if topic in ("events", "milestones"):
        return records(result, cite, projects, topic, window)
    if done is None:
        done = bool(re.search(r"已完成|(?<![未没不])完成(?:了|的|多少)", question))
    if kind is None:
        kind = "todo" if "普通待办" in question else "all"
    rows = items_for(user, scope=scope, archived=archived, project_id=project.pk if project else None,
                     window=window, stats_only=portfolio, kind=kind, status="done" if done else "")
    if assignee is not None:
        rows = [r for r in rows if r.get("assignee") == assignee.username]
    if remediation is None:
        remediation = "整改" in question and kind == "all" and "普通" not in question
    if remediation:
        rows = [r for r in rows if r["item_kind"] != "todo"]
    touched = {pid for row in rows for pid in row["project_ids"]}
    name = f"「{project.name}」" if project else {None: "全部项目（含归档）", True: "归档项目", False: "在办项目"}[archived]
    if topic == "involved":
        name = "我汇报或跟进的项目"
    if assignee is not None:
        assignee_label = _display_name(assignee)
        label = f"{assignee_label} 的待办"
    else:
        label = "个人工作强度" if mine else "项目总览" if portfolio else "项目待办" if project else "跨项目待办"
    if remediation:
        label += " · 仅事件整改"
    elif kind == "todo":
        label += " · 仅普通待办"
    if done:
        label += " · 已完成"
    lines = [f"{label} · {name} · {window_label(window)}"]
    if flags is None or either is None:
        parsed_flags, parsed_either = spotlight(question)
        flags = list(parsed_flags) if flags is None else list(flags)
        either = parsed_either if either is None else bool(either)
    else:
        flags = list(flags)
    selected = selected_rows(rows, flags, either, today)
    if include_stats:
        result["_stats"] = task_stats(
            ("todo" if row["item_kind"] == "todo" else "remediation",
             row["status"] == "done", row["block_reason"], row["overdue"])
            for row in selected
        )
        result["_stats"]["archived"] = {None: "all", True: "archived", False: "active"}[archived]
    counts = counters(rows, today)
    if portfolio:
        projects = projects.select_related("reporter").only(
            "id", "name", "status", "risk", "archived_at", "reporter__username", "reporter__first_name"
        )
        want_summary = with_summary if with_summary is not None else bool(re.search(r"进展|进度|总结|汇总", question))
        if want_summary:
            latest = ProjectSummary.objects.filter(project_id=OuterRef("pk")).order_by("-end_date", "-pk")
            if window[1]:
                latest = latest.filter(end_date__gte=window[1])
            if window[2]:
                latest = latest.filter(start_date__lte=window[2])
            projects = projects.annotate(latest_progress=Subquery(latest.values("progress")[:1]))
        projects = list(projects)
        archived_count = sum(bool(p.archived_at or p.status in ("completed", "paused")) for p in projects)
        counts = f"共 {len(projects)} 个项目，在办 {len(projects) - archived_count} 个，归档 {archived_count} 个。待办{counts}"
        cite(ctype="project", title="项目管理", subtitle="核对项目名单与状态", route="/projects")
        lines.append(("筛选前" if flags else "") + counts)
        focus = result["_focus"] = {"tool": "projects"}
        lines.extend(project_lines(projects, selected, flags, cite, focus,
                                   overall=not (window[0] or flags or done or remediation or kind == "todo")))
        result["_total_matched"] = focus.pop("total")
        result["_displayed_count"] = len(focus["projects"])
        if focus["projects"]:
            result["suggestions"] = ["第一个项目进展怎么样？", "全部项目有哪些逾期任务？", "本周我的工作量"]
    else:
        fixes = sum(r["item_kind"] != "todo" for r in rows)
        subject_label = (
            f"「{_display_name(assignee)}」负责的事项" if assignee is not None
            else "本人负责的事项" if mine else "事项"
        )
        counts = f"{subject_label}涉及 {len(touched)} 个项目，{counts}"
        lines.extend([("筛选前" if flags else "") + counts, f"普通待办 {len(rows) - fixes} 项，事件整改 {fixes} 项。"])
        if len(flags) > 1 and not selected:
            cite(ctype="todo", title="待办筛选说明", subtitle="逐项核对筛选条件", route="/todos")
        if len(flags) <= 1:
            key, start, end = window
            query = {"scope": scope, "filter": flags[0] if flags else "all"}
            if assignee is not None:
                query["assignee"] = assignee.username
            if done:
                query["status"] = "done"
            if kind == "todo":
                query["kind"] = "todo"
            if project:
                query["project_id"] = project.pk
            if key:
                query["date_by"] = key
            if start:
                query["date_from"] = start.isoformat()
            if end:
                query["date_to"] = end.isoformat()
            for part in ([False, True] if archived is None else [archived]):
                params = {**query, "archived": "1"} if part else query
                for task_kind in (("short_remediation", "long_remediation") if remediation else ("",)):
                    if task_kind:
                        params["kind"] = task_kind
                    title = KIND_LABELS.get(task_kind, "待办列表")
                    subtitle_owner = _display_name(assignee) if assignee is not None else ("本人" if mine else "全站")
                    cite(ctype="todo", title=("归档项目" if part else "在办项目") + " · " + title,
                         subtitle=subtitle_owner + " · " + window_label(window),
                         route="/todos?" + urlencode(params))
        selected.sort(key=lambda r: (r["status"] == "done", not r["overdue"], not r["block_reason"],
                                     r["end_date"] or "9999-12-31"))
        result["_focus"] = {
            "tool": topic, "project": project.pk if project else None, "mine": mine,
            "assignee": assignee.username if assignee is not None else "",
            "tasks": task_refs(selected[:5]), "flags": flags, "either": either, "done": done,
            "dates": [str(value) if value else "" for value in window], "remediation": remediation,
        }
        result["_total_matched"] = len(selected)
        result["_displayed_count"] = min(len(selected), 5)
        if selected:
            lines.append(f"符合条件 {len(selected)} 项" + ("，列出前 5 项。" if len(selected) > 5 else "。"))
        else:
            lines.append("这个范围内没有符合条件的任务。")
        for row in selected[:5]:
            state = "已完成" if row["status"] == "done" else task_details(row, today)
            owner = "" if (mine or assignee is not None) else " · " + (row["assignee_name"] or row["assignee"] or "未分配")
            lines.append(f"- {row['project_name']} · {KIND_LABELS[row['item_kind']]} · "
                         f"{_clip(row['title'], 64)}{owner}（{state}）")
            task_link(cite, row)
        if mine:
            lines.append("按当前经办人和任务状态统计。系统未记录实际工时，无法据此判断加班或疲劳程度。")
    if any(len(row["project_ids"]) > 1 for row in rows):
        lines.append("共享整改在关联项目中都能查到，汇总只算一次。")
    result["answer"] = sanitize_text("\n".join(lines))
    result["_computed"] = True
    if selected:
        result["_model_basis"] = label + "。" + counts
    return result


def answer(user, question, topic, context, project, *, focused=False):
    return query_work_items(user, topic=topic, question=question, context=context, project=project, focused=focused)
