"""Read-only application tools for /assistant/ask. All object resolution stays in this process."""
from datetime import date
from functools import partial
import re

from django.db.models import Q
from django.utils import timezone

from . import assistant, assistant_entities as entities, assistant_knowledge as knowledge
from . import assistant_navigation, assistant_planner as planner
from . import assistant_reports, assistant_workload
from .http import local_date_bounds
from .models import Meeting, Project, ProjectSummary, RemediationTask, Todo
from .quarterly import verify_session
from .work_items import items_for
from .writing_projects import rate

STAGE_LABELS = {
    "notes": "正在检索相关经验…",
    "note": "正在读取经验原文与处理记录…",
    "related": "正在核对关联事件与未完任务…",
    "projects": "正在汇总项目进展…",
    "project": "正在查看项目进展与风险…",
    "tasks": "正在查阅任务与整改清单…",
    "task": "正在查看待办详情…",
    "mine": "正在统计你的待办与进度…",
    "meetings": "正在查阅会议列表…",
    "meeting": "正在查阅会议议程与纪要…",
    "events": "正在查阅生产事件…",
    "milestones": "正在查阅里程碑…",
    "risks": "正在梳理重点关注项目…",
    "weekly": "正在整理本周汇报材料…",
    "load": "正在统计团队任务负荷…",
    "stale": "正在检查长期未更新项目…",
    "repeated": "正在检查重复故障…",
    "search": "正在检索全站记录…",
    "guide": "正在定位功能入口…",
    "summary": "正在整理周会发言草稿…",
    "todo_draft": "正在整理待办建议草稿…",
    "analyze": "正在阅读原文并整理分析…",
}


def _emit(callback, *args):
    if callback is not None:
        callback(*args)


def missing(kind="项目"):
    route = "/projects" if kind == "项目" else "/meetings"
    return {"answer": f"还不能确定是哪一个{kind}。请告诉我{kind}全名，或打开详情后再问。",
            "citations": [{"type": "project" if kind == "项目" else "meeting", "title": kind + "列表",
                           "route": route, "subtitle": f"选择{kind}"}], "suggestions": [], "state": {},
            "label": f"确认{kind}"}


def meeting_list(user, question, rows, plan):
    try:
        period = knowledge.time_range(question, plan, {})
    except (ValueError, OverflowError):
        return {**missing("会议"), "answer": "无法确认会议日期。可说“今天有哪些会议”或“下周有哪些会议”。"}
    scope = "近期会议"
    if period:
        start, end = period
        left, right = local_date_bounds(start, end)
        rows = rows.filter(Q(scheduled_at__gte=left, scheduled_at__lt=right)
                           | Q(scheduled_at=None, start_date__lte=end, end_date__gte=start))
        scope = str(start) if start == end else f"{start} 至 {end}"
    for code, label in assistant.MEETING_STATUS_LABELS.items():
        if label in question or (code == "ended" and re.search(r"开过|开完|开了|已结束|召开过", question)):
            rows = rows.filter(status=code)
            break
    for code, label in assistant.MEETING_KIND_LABELS.items():
        if label in question and not re.search(r"[本这上下]" + label, question):
            rows = rows.filter(kind=code)
            break
    total = rows.count()
    visible = list(rows.order_by("-start_date", "-pk")[:5])
    lines = [f"{scope}，共 {total} 场。" + ("以下展示前 5 场。" if total > len(visible) else "")]
    citations = []
    cite = partial(assistant._add_citation, citations, set(), user)
    for i, meeting in enumerate(visible, 1):
        if meeting.scheduled_at:
            when = timezone.localtime(meeting.scheduled_at).strftime("%Y-%m-%d %H:%M")
        else:
            when = ("" if meeting.status == "ended" else "时间待定，") + f"汇报周期 {meeting.start_date} 至 {meeting.end_date}"
        status = assistant.MEETING_STATUS_LABELS.get(meeting.status, meeting.status)
        lines.append(f"{i}. {meeting.title}（{status}）　{when}")
        route = f"/meetings/{meeting.pk}" + ("/minutes" if meeting.status == "ended" else "")
        cite(ctype="meeting", title=meeting.title, subtitle=status + " · " + when, route=route)
    cite(ctype="meeting", title="会议中心", subtitle="查看全部会议", route="/meetings")
    return {"answer": "\n".join(lines), "citations": citations, "scope": scope,
            "suggestions": ["第一场的议程和结论是什么？"] if visible else ["最近的会议有哪些？"],
            "state": {"tool": "meetings", "meetings": [m.pk for m in visible]},
            "list_meta": {"kind": "meetings", "page": 1, "total": total, "has_prev": False, "has_next": False}}


def meetings(user, question, context, state, plan):
    rows = Meeting.objects.filter(voided_at__isnull=True).select_related("host")
    if plan["tool"] == "meetings":
        return meeting_list(user, question, rows, plan)
    index = planner.ordinal(question)
    ids = state.get("meetings", [])
    named = [pk for pk, title in rows.values_list("pk", "title").iterator() if title and title in question]
    if index is not None and 1 <= index <= len(ids) and ids[index - 1] in named:
        pk = ids[index - 1]
    elif len(named) == 1:
        pk = named[0]
    elif named:
        return {**missing("会议"), "answer": "找到多场同名会议，请先按日期查找，再告诉我是第几场。"}
    elif index is not None:
        pk = ids[index - 1] if 1 <= index <= len(ids) else None
    elif planner.MEETING_CURRENT.search(question):
        _, _, current = assistant._resolve_context(context, question)
        pk = current.pk if current else (ids[0] if len(ids) == 1 and not context.get("meeting_id") else None)
    elif len(ids) == 1 and re.search(r"刚才|之前|那场|上次|结论呢|议程呢|议题呢|定了什么", question):
        pk = ids[0]
    else:
        pk = None
    meeting = rows.filter(pk=pk).first() if pk else None
    if not meeting:
        return missing("会议")
    on_meeting = assistant._MEETING_ROUTE_RE.match(context.get("route", ""))
    current_context = context if (context.get("meeting_id") or (int(on_meeting[1]) if on_meeting else None)) == pk else {}
    prev_focus = state.get("meeting_focus") if isinstance(state.get("meeting_focus"), dict) else {}
    if not current_context and prev_focus.get("id") == pk:
        current_context = {k: prev_focus[k] for k in ("edition", "revision") if k in prev_focus}
    text, cites, suggestions = assistant._build_meeting_answer(user, meeting, question, current_context)
    meeting_focus = {"id": pk, "title": meeting.title}
    for k in ("edition", "revision"):
        if current_context.get(k):
            meeting_focus[k] = current_context[k]
    return {"answer": text, "citations": cites, "suggestions": suggestions, "scope": meeting.title,
            "state": {"tool": "meeting", "meetings": [pk], "meeting_focus": meeting_focus}}


def project_for(question, context, state, tool, *, keyword=""):
    if planner.GLOBAL.search(question) or tool in ("risks", "load", "repeated", "stale"):
        return None, tool == "project", []
    active, named, _ = assistant._resolve_context(context, question)
    if named:
        return named, True, []
    if keyword and tool in ("project", "tasks", "summary", "todo_draft"):
        fuzzy = entities.fuzzy_projects(keyword)
        if len(fuzzy) == 1:
            return Project.objects.select_related("group", "reporter").filter(pk=fuzzy[0][0]).first(), True, []
        if len(fuzzy) > 1:
            return None, tool == "project", fuzzy
    if planner.CURRENT.search(question):
        return active, True, []
    index = planner.ordinal(question)
    if index and state.get("projects"):
        if not 1 <= index <= len(state["projects"]):
            return None, True, []
        return Project.objects.select_related("group", "reporter").filter(pk=state["projects"][index - 1]).first(), True, []
    if state.get("project") and (
            tool in ("summary", "todo_draft") or planner.REFER.search(question)
            or tool == "project" and planner.PROJECT_DETAIL.fullmatch(assistant_navigation.compact(question))
            or planner.REFINE_WORK.fullmatch(assistant_navigation.compact(question))
            or tool == "notes" and (knowledge.NEXT.search(question) or knowledge.PREVIOUS.search(question)
                                    or knowledge.is_refinement(question))):
        return Project.objects.select_related("group", "reporter").filter(pk=state["project"]).first(), True, []
    return None, tool == "project", []


def project_progress(project, rows, cite):
    """Prefer the latest submitted summary, then recorded outcomes, over a list of task titles."""
    last = ProjectSummary.objects.filter(project=project).exclude(progress="").order_by("-end_date", "-pk").first()
    if last:
        cite(ctype="summary", title=project.name + " · 项目总结", subtitle=f"{last.start_date} 至 {last.end_date}",
             route=f"/projects/{project.pk}?tab=summaries")
        return f"最近总结（{last.start_date} 至 {last.end_date}）　" + assistant._clip(last.progress, 240)
    updates = []
    for row in rows:
        if row["status"] == "done":
            progress = row.get("outcome") or row["title"]
            updates.append((0, row, "已完成" + assistant._clip(progress, 100)))
        elif row.get("progress"):
            updates.append((1, row, assistant._clip(row["progress"], 100)))
    details = []
    for _, row, phrase in sorted(updates, key=lambda x: x[0])[:2]:
        assistant_reports.task_link(cite, row)
        details.append(phrase.rstrip("。"))
    return "，".join(details) + "。" if details else ""


def project_brief(user, project):
    rows = items_for(user, scope="all", archived=None, project_id=project.pk)
    pending = [row for row in rows if row["status"] != "done"]
    status = assistant.PROJECT_STATUS_LABELS.get(project.status, project.status)
    citations = []
    cite = partial(assistant._add_citation, citations, set(), user)
    cite(ctype="project", title=project.name, subtitle=status, route=f"/projects/{project.pk}")
    lines = [f"{project.name}　{rate(len(rows) - len(pending), len(rows))}",
             f"{status} · 汇报人 {assistant._display_name(project.reporter)}"]
    if progress := project_progress(project, rows, cite):
        lines.append(progress)
    if project.risk:
        lines.append("当前风险　" + assistant._clip(project.risk, 140))
    if pending:
        blocked = [r for r in pending if r["block_reason"]]
        late = [r for r in pending if r["overdue"]]
        lines.append(f"还有 {len(pending)} 项未完成，其中 {len(late)} 项逾期、{len(blocked)} 项阻塞。")
        active = sorted(pending, key=lambda r: (not r["block_reason"], not r["overdue"], r["end_date"] or "9999-12-31"))
        top = active[0]
        if blocked:
            lines.append(f"当前卡在「{assistant._clip(top['title'], 65)}」，{assistant._clip(top['block_reason'], 90)}。")
        elif top.get("end_date"):
            lines.append(f"「{assistant._clip(top['title'], 65)}」的截止日为 {top['end_date']}。")
        for row in active[:2]:
            assistant_reports.task_link(cite, row)
    return {"answer": "\n".join(lines), "citations": citations, "scope": project.name,
            "suggestions": (["只看还没做完的"] if pending else []) + ["帮我整理一下，周会上说", "全部项目进展"],
            "state": {"tool": "project", "project": project.pk}}


def draft(user, project, note, tool):
    """Prepare structured plain text only. No save, notification, issue, actor or date is inferred."""
    from . import assistant_tools as tools_mod

    todo = tool == "todo_draft"
    if note:
        result = knowledge.detail(user, note, tool)
        body = result.pop("handled")
        source = ("事件处理记录中提到，" + "。".join(s.rstrip("。") for s in body[:2]) + "。"
                  if body else f"《{assistant._clip(note.title, 60)}》中的做法可供参考　" + assistant._clip(note.content, 250))
        rows = result.pop("rows")
        pending = result.pop("pending")
    elif project:
        rows = items_for(user, scope="all", archived=None, project_id=project.pk)
        pending = [row for row in rows if row["status"] != "done"]
        pending.sort(key=lambda r: (not r["block_reason"], not r["overdue"], r["end_date"] or "9999-12-31"))
        source = ""
        result = {"citations": [], "state": {"project": project.pk, "tool": tool}}
    else:
        return missing()
    cite = partial(assistant._add_citation, result["citations"], set(), user)
    cite(ctype="project", title=project.name, subtitle="核对项目进展", route=f"/projects/{project.pk}")
    progress_text = source
    risk_text = ""
    plans_text = ""
    advice_text = ""
    if not note:
        progress_text = project_progress(project, rows, cite)
        if project.risk:
            risk_text = assistant._clip(project.risk, 160).rstrip("。") + "。"
    for row in pending[:3]:
        assistant_reports.task_link(cite, row)
    headline = rate(sum(r["status"] == "done" for r in rows), len(rows))
    title = f"{project.name} · " + ("待办建议" if todo else "周会汇报")
    if pending:
        actions = []
        for row in pending[:3]:
            text = assistant._clip(row["title"], 100)
            if row.get("block_reason"):
                text += "（受阻于" + assistant._clip(row["block_reason"], 100) + "）"
            actions.append(text)
        scope = "相关工作" if note else "项目"
        lead = f"{scope}还有 {len(pending)} 项未完成，" + ("其中包括" if len(pending) > 3 else "分别是" if len(pending) > 1 else "即")
        plans_text = lead + "、".join(actions) + "。"
        if todo:
            advice_text = "建议核对以上事项的最新进展和验收依据，避免重复建单。"
    elif todo:
        plans_text = "建议核对现有记录是否需要补充后续工作，负责人和排期由你确认。"
    else:
        plans_text = "当前没有查到关联的未完成工作。" if note else "目前没有未完成的项目任务。"

    top = pending[0] if pending else None
    payload = tools_mod.build_draft_payload(
        draft_kind="todo" if todo else "summary",
        title=title,
        project=project,
        user=user,
        progress_text=progress_text,
        risk_text=risk_text,
        plans_text=plans_text,
        advice_text=advice_text,
        headline=headline,
        top_pending=top,
        note=note,
    )
    result["_draft_meta"] = {
        "draft_kind": "todo" if todo else "summary",
        "title": title,
        "project": project,
        "user": user,
        "progress_text": progress_text,
        "risk_text": risk_text,
        "plans_text": plans_text,
        "headline": headline,
        "top_pending": top,
        "note": note,
    }
    result.update(answer="待办建议已整理，未创建任务。请核对是否与已有工作重复。" if todo
                  else "已整理成周会发言，尚未保存。", draft=payload, scope=project.name,
                  suggestions=["帮我整理一下，周会上说"] if todo else ["整理成待办，给我确认"])
    return result


def task_detail(user, question, state):
    refs = state.get("tasks", [])
    index = planner.ordinal(question)
    if index is None and len(refs) > 1:
        return {"answer": "你问的是刚才列出的哪一项？可以直接点对应项，或说“第二项谁负责”。",
                "citations": [], "suggestions": [f"第{i}项谁负责？" for i in range(1, min(3, len(refs)) + 1)],
                "state": state, "label": "确认待办"}
    index = 1 if index is None else index
    if 1 <= index <= len(refs):
        kind, pk, pid = refs[index - 1]
        rows = items_for(user, scope="mine" if state.get("mine") else "all", project_id=pid, archived=None)
        row = next((r for r in rows if r["item_kind"] == kind and r["id"] == pk), None)
        if row:
            citations = []
            cite = partial(assistant._add_citation, citations, set(), user)
            assistant_reports.task_link(cite, row)
            owner = row["assignee_name"] or row["assignee"] or "未指定"
            status = {"done": "已完成", "doing": "进行中"}.get(row["status"], "未完成")
            lines = [f"「{row['title']}」　{status}", f"跟进人　{owner}", assistant_reports.task_details(row, timezone.localdate())]
            for key, label in (("progress", "进展"), ("outcome", "结果"), ("next_steps", "下一步")):
                if row.get(key):
                    lines.append(label + "　" + assistant._clip(row[key], 140))
            return {"answer": "\n".join(lines), "citations": citations, "scope": row["project_name"],
                    "state": {"tool": "task", "project": pid, "tasks": [refs[index - 1]], "mine": state.get("mine", False)},
                    "suggestions": [row["project_name"] + "进度怎么样？", "我的待办"]}
    return {"answer": "没有找到对应的待办，请重新查询后选择列表里的序号。",
            "citations": [{"type": "todo", "title": "待办列表", "route": "/todos", "subtitle": "查看当前任务"}],
            "suggestions": ["我的待办", "所有项目有哪些逾期任务？"]}


def analysis_sources(user, question, state, plan):
    """Follow the signed selection back to the read tools, never to a browser-supplied answer."""
    from . import assistant_tools as tools_mod

    tool = state.get("tool")
    index = planner.ordinal(question)
    if state.get("bundle") and len(state["bundle"]) > 1 and index is None and not plan.get("keyword"):
        sections, citations = [], []
        seen_cites = set()
        cite_add = partial(assistant._add_citation, citations, seen_cites, user)
        for idx, step in enumerate(state["bundle"][:3], 1):
            sub_res = tools_mod.execute_tool(user, step["tool"], step.get("args") or {}, context={}, state=state)
            sections.append(f"【{idx}. {sub_res['label']} · {sub_res['scope']}】\n{sub_res['facts']}")
            for c in sub_res.get("citations") or []:
                cite_add(ctype=c["type"], title=c["title"], subtitle=c.get("subtitle", ""), route=c["route"])
        combined = "\n\n".join(sections)
        return {"answer": combined, "_evidence": combined, "citations": citations,
                "suggestions": ["再精简一点", "整理成待办，给我确认"], "state": state}
    if ("ids" in state or "list_ids" in state) and tool != "related":
        list_ids = state.get("list_ids") or state.get("ids") or []
        selected = state.get("selected_notes") or state.get("ids") or list_ids
        if index is not None:
            ids = list_ids[index - 1:index] if 1 <= index <= len(list_ids) else []
        elif plan.get("keyword"):
            ids = knowledge.title_matches(user, list_ids, plan["keyword"])
        else:
            ids = list_ids if re.search(r"对比|比较|两篇|这几篇|全部", question) else selected
        cite_events = bool(re.search(r"事件|处置|处理|故障|解决", question))
        return knowledge.reading(user, state, ids, include_related=True, cite_events=cite_events)
    if tool == "related":
        return dispatch(user, question, {}, state, {"tool": "related"})
    if state.get("meetings") or state.get("meeting_focus"):
        mf = state.get("meeting_focus") if isinstance(state.get("meeting_focus"), dict) else {}
        ids = state.get("meetings") or ([mf["id"]] if mf.get("id") else [])
        if index is not None:
            ids = ids[index - 1:index] if 1 <= index <= len(ids) else []
        rows = Meeting.objects.filter(pk__in=ids, voided_at__isnull=True).select_related("host")
        meetings_by_id = {m.pk: m for m in rows}
        if not ids or len(meetings_by_id) != len(ids):
            return missing("会议")
        texts, cites = [], []
        for pk in ids:
            m_ctx = {k: mf[k] for k in ("edition", "revision") if k in mf} if mf.get("id") == pk else {}
            body, links, _ = assistant._build_meeting_answer(user, meetings_by_id[pk], question, m_ctx)
            texts.append(body)
            cites.extend(links)
        next_state = {"tool": "meeting" if len(ids) == 1 else "meetings", "meetings": ids}
        if mf:
            next_state["meeting_focus"] = mf
        return {"answer": "\n\n".join(texts), "citations": cites, "suggestions": [], "state": next_state}
    if tool == "task" or (state.get("tasks") and index is not None):
        return task_detail(user, question, state)
    if state.get("projects") and index is not None:
        return dispatch(user, question, {}, state, {"tool": "project"})
    project = None
    if state.get("project"):
        project = Project.objects.select_related("group", "reporter").filter(pk=state["project"]).first()
        if not project:
            return missing()
    if tool in ("project", "summary", "todo_draft") and project:
        return project_brief(user, project)
    if state.get("report"):
        answer_text, cites = assistant_reports.answer(state["report"], user, state["query"], project)
        return {"answer": answer_text, "citations": cites, "state": state, "suggestions": []}
    if tool in ("mine", "tasks", "projects", "involved", "events", "milestones"):
        assignee = None
        if state.get("assignee"):
            res_st, person, _ = entities.resolve_person_strict(state["assignee"])
            if res_st == "ok":
                assignee = person
        dates = state.get("dates") or []
        window = None
        if len(dates) == 3 and dates[0]:
            window = (
                dates[0],
                date.fromisoformat(dates[1]) if dates[1] else None,
                date.fromisoformat(dates[2]) if dates[2] else None,
            )
        result = assistant_workload.query_work_items(
            user,
            topic=tool,
            question=state.get("query", ""),
            context=state.get("filters_context", {}),
            project=project,
            assignee=assignee,
            flags=state.get("flags"),
            either=state.get("either"),
            done=state.get("done"),
            remediation=state.get("remediation"),
            window=window,
            focused=bool(project),
        )
        return {"answer": result["answer"], "citations": result["citations"], "suggestions": result["suggestions"],
                "state": {**state, **result.get("_focus", {})}}
    if tool in ("risks", "weekly", "load", "stale", "repeated"):
        return dispatch(user, state.get("query", ""), {}, state, {"tool": tool})
    return {"answer": "还没有可分析的站内记录。请先查找经验、项目、待办或会议。",
            "citations": [], "suggestions": ["最近有新增的经验帖吗？", "全部项目进展"]}


def _typed_work_dispatch(user, question, context, state, plan, tool, project, focused, assignee):
    """Call assistant_workload.query_work_items with structured arguments — zero string concatenation."""
    today = timezone.localdate()
    norm_q = (
        re.sub(r"卡住|受阻|卡点", "阻塞", knowledge.normalize_days(question))
        .replace("超期", "逾期")
        .replace("没做完", "未完成")
    )
    refining = (
        tool in ("tasks", "mine")
        and tool == state.get("tool")
        and bool(planner.REFINE_WORK.fullmatch(assistant_navigation.compact(question)))
    )
    if refining and assignee is None and state.get("assignee"):
        assignee, _ = entities.resolve_person("", hint=state["assignee"])

    remediation = "整改" in norm_q and "普通" not in norm_q
    if refining and state.get("remediation"):
        remediation = True

    done = bool(re.search(r"已完成|(?<![未没不])完成(?:了|的|多少)", norm_q))
    flags, either = assistant_workload.spotlight(norm_q)

    has_status_word = bool(re.search(r"逾期|阻塞|临期|完成", norm_q))
    if refining and not has_status_word:
        if state.get("done"):
            done = True
        flags = list(state.get("flags", []))
        either = bool(state.get("either", False))

    plan_status = plan.get("status")
    if tool in ("tasks", "mine", "projects") and plan_status and not has_status_word:
        if plan_status == "done":
            done = True
        elif plan_status in ("overdue", "blocked", "due_soon", "pending"):
            flags = [plan_status]
            either = False

    window = None
    q_for_date = norm_q.replace(project.name, "") if project else norm_q
    if re.search(r"最近|近期|这几天", q_for_date) and not re.search(r"\d|[上本这下](?:个)?(?:周|月)|今天|昨天", q_for_date):
        q_for_date = re.sub(r"最近|近期|这几天", "近7天", q_for_date)
    try:
        span = assistant_workload.bounds(re.sub(r"\s+", "", q_for_date), today)
    except ValueError:
        window = None
    else:
        if "未排期" in q_for_date or "无排期" in q_for_date:
            window = ("unscheduled", None, None)
        elif span:
            window = assistant_workload.work_window(q_for_date, today, {})
        elif refining and state.get("dates") and state["dates"][0]:
            key, left, right = state["dates"]
            window = (
                key,
                date.fromisoformat(left) if left else None,
                date.fromisoformat(right) if right else None,
            )
        elif plan.get("period") and not re.search(r"不限|之前|以前|历史", q_for_date):
            period_span = assistant_workload.bounds(knowledge.PERIODS[plan["period"]], today)
            if period_span:
                window = ("period", *period_span)
        else:
            window = ("", None, None)

    result = assistant_workload.query_work_items(
        user,
        topic=tool,
        question=norm_q,
        context={},
        project=project,
        assignee=assignee,
        flags=flags,
        either=either,
        done=done,
        remediation=remediation,
        window=window,
        focused=focused,
    )
    focus = result.get("_focus", {"tool": tool, "project": project.pk if project else None})
    focus["query"] = assistant.sanitize_text(norm_q)[:500]
    scope = (
        assistant._display_name(assignee) if assignee is not None
        else "本人" if tool == "mine"
        else project.name if project else "全站"
    )
    return {"answer": result["answer"], "citations": result["citations"], "suggestions": result["suggestions"],
            "scope": scope, "state": focus}


def dispatch_compound(user, question, context, state, steps):
    """Execute 2-3 read-only sub-steps using EACH step's own validated parameters (never re-parsing full question)."""
    from . import assistant_tools as tools_mod

    sections = []
    citations = []
    seen_cites = set()
    cite_add = partial(assistant._add_citation, citations, seen_cites, user)
    merged_state = {"tool": "analyze", "bundle": []}
    for idx, sub in enumerate(steps[:3], 1):
        cname, cargs = tools_mod.normalize_legacy_plan(sub)
        sub_res = tools_mod.execute_tool(user, cname, cargs, context=context, state=state, question="")
        label = sub_res.get("label") or planner.TOOLS.get(sub["tool"], sub["tool"])
        scope = sub_res.get("scope") or ""
        header = f"【{idx}. {label} · {scope}】" if scope else f"【{idx}. {label}】"
        sections.append(f"{header}\n{sub_res['facts']}")
        for c in sub_res.get("citations", []):
            cite_add(ctype=c["type"], title=c["title"], subtitle=c.get("subtitle", ""), route=c["route"])
        if sub_res["status"] in ("ok", "empty"):
            merged_state["bundle"].append({"tool": sub_res["tool"], "args": sub_res["args"]})
        sub_state = sub_res.get("state_patch") or {}
        if sub_state.get("project") and "project" not in merged_state:
            merged_state["project"] = sub_state["project"]
        if sub_state.get("ids"):
            merged_state.setdefault("ids", []).extend(sub_state["ids"])
    combined = "\n\n".join(sections)
    return {
        "answer": combined,
        "_evidence": combined,
        "citations": citations,
        "suggestions": ["再精简一点", "帮我提炼成周会要点", "把其中风险整理成待办"],
        "scope": "跨项对比汇总",
        "label": "综合对比分析",
        "state": merged_state,
    }


def dispatch(user, question, context, state, plan):
    if plan.get("steps"):
        return dispatch_compound(user, question, context, state, plan["steps"])
    tool = plan["tool"]
    if tool == "analyze":
        return analysis_sources(user, question, state, plan)
    if tool == "task":
        return task_detail(user, question, state)
    if tool in ("meetings", "meeting"):
        return meetings(user, question, context, state, plan)
    if tool == "guide":
        info = assistant._navigation_answer(user, plan["feature"], context, question)
        info.pop("_navigation")
        return info
    if tool == "search":
        term = plan.get("keyword") or question
        text, cites, suggestions = assistant._build_fulltext_search_answer(user, term)
        return {"answer": text, "citations": cites, "suggestions": suggestions}

    assignee = None
    if tool in ("tasks", "mine"):
        hint = (plan.get("assignee") or "").strip()
        if hint:
            res_st, person, candidates = entities.resolve_person_strict(hint)
            if res_st == "not_found":
                return {
                    "answer": f"未找到名为「{hint}」的在职成员，请核对姓名或账号（未执行全站查询）。",
                    "citations": [],
                    "suggestions": ["我有哪些待办？", "成员待办负荷"],
                    "state": {},
                    "label": "确认成员",
                }
            if res_st == "ambiguous":
                names = "、".join(c["name"] for c in candidates)
                return {
                    "answer": f"找到多位匹配的成员（{names}），请指明具体姓名或账号。",
                    "citations": [{"type": "todo", "title": "待办列表", "route": "/todos", "subtitle": "按经办人筛选"}],
                    "suggestions": [f"{c['name']}有哪些逾期待办？" for c in candidates[:3]],
                    "state": {},
                    "label": "确认成员",
                }
            if res_st == "ok":
                assignee = person
                if tool == "mine":
                    tool = "tasks"
        elif tool == "tasks" and not re.search(r"我|本人|全站|全部|所有", question):
            assignee, candidates = entities.resolve_person(question)
            if candidates:
                names = "、".join(c["name"] for c in candidates)
                return {
                    "answer": f"找到多位匹配的成员（{names}），请指明具体姓名或账号。",
                    "citations": [{"type": "todo", "title": "待办列表", "route": "/todos", "subtitle": "按经办人筛选"}],
                    "suggestions": [f"{c['name']}有哪些逾期待办？" for c in candidates[:3]],
                    "state": {},
                    "label": "确认成员",
                }

    kw = (plan.get("keyword") or "").strip()
    if kw and tool in ("project", "tasks") and not planner.GLOBAL.search(question):
        p_st, strict_proj, strict_cands = entities.resolve_project_strict(kw)
        if p_st == "not_found":
            return {
                "answer": f"未找到名为「{kw}」的项目，请核对项目全名（未执行全站查询）。",
                "citations": [{"type": "project", "title": "项目管理", "subtitle": "查看有效项目", "route": "/projects"}],
                "suggestions": ["全部项目进展"],
                "state": {},
                "label": "确认项目",
            }
        if p_st == "ambiguous":
            names = "、".join(c["name"] for c in strict_cands)
            return {
                "answer": f"找到多个匹配的项目（{names}），你想查哪一个？",
                "citations": [{"type": "project", "title": c["name"], "subtitle": "打开项目详情", "route": f"/projects/{c['id']}"}
                              for c in strict_cands[:4]],
                "suggestions": [f"{c['name']}进度怎么样？" for c in strict_cands[:3]],
                "state": {},
                "label": "确认项目",
            }
        project, focused, ambiguous_projects = strict_proj, True, []
    else:
        project, focused, ambiguous_projects = project_for(question, context, state, tool, keyword=kw)
    if ambiguous_projects and focused and not project:
        names = "、".join(name for _, name in ambiguous_projects)
        return {
            "answer": f"找到多个匹配的项目（{names}），你想查哪一个？",
            "citations": [{"type": "project", "title": name, "subtitle": "打开项目详情", "route": f"/projects/{pk}"}
                          for pk, name in ambiguous_projects[:4]],
            "suggestions": [f"{name}进度怎么样？" for _, name in ambiguous_projects[:3]],
            "state": {},
            "label": "确认项目",
        }
    if focused and not project:
        return missing()
    if tool == "notes":
        paging = knowledge.NEXT.search(question) or knowledge.PREVIOUS.search(question)
        refine = (not planner.GLOBAL.search(question) and not planner.CURRENT.search(question)
                  and (paging or knowledge.is_refinement(question)))
        prior = state if refine and state.get("tool") == "notes" else {}
        return knowledge.note_list(user, question, plan, project, prior)
    if tool in ("note", "related", "summary", "todo_draft"):
        note = None
        if tool in ("note", "related") or (state.get("ids") and not planner.CURRENT.search(question)
                                          and not planner.GLOBAL.search(question)
                                          and (not project or project.pk == state.get("project"))):
            note, problem = knowledge.resolve_note(user, state, planner.ordinal(question))
            if problem:
                return problem
            if project and project.pk != note.project_id:
                return knowledge.clarification("刚才选中的经验属于另一个项目。请按指定项目重新查找经验。")
            project = note.project
        if tool in ("summary", "todo_draft"):
            return draft(user, project, note, tool)
        result = knowledge.detail(user, note, tool, state=state)
        pending = result.pop("pending")
        result.pop("rows")
        result.pop("handled")
        if tool == "related":
            result["state"]["tasks"] = assistant_reports.task_refs(pending[:5])
            cite = partial(assistant._add_citation, result["citations"], set(), user)
            for row in pending[:3]:
                assistant_reports.task_link(cite, row)
        return result
    scope = project.name if project else "全站"
    focus = {"tool": tool, "project": project.pk if project else None}
    if tool == "project":
        return project_brief(user, project)
    if tool in ("risks", "weekly", "load", "stale", "repeated"):
        answer_text, cites = assistant_reports.answer("health" if tool == "risks" else tool, user, question, project)
        return {"answer": answer_text, "citations": cites, "suggestions": ["哪些任务已经逾期？"],
                "scope": "在办项目" if tool in ("risks", "stale", "load") else scope, "state": focus}
    return _typed_work_dispatch(user, question, context, state, plan, tool, project, focused, assignee)


def _entity_fingerprint(user, state):
    """Lightweight DB version/existence fingerprint for objects backing a draft or analysis."""
    if not state:
        return ()
    fp = []
    note_ids = state.get("list_ids", state.get("ids")) or []
    if note_ids:
        rows = list(
            knowledge.note_rows(user).filter(pk__in=note_ids)
            .order_by("pk")
            .values_list("pk", "updated_at")
        )
        fp.append(("notes", tuple(rows), len(note_ids)))
    project_ids = set(state.get("projects") or [])
    if state.get("project"):
        project_ids.add(state["project"])
    if project_ids:
        projects = Project.objects.filter(pk__in=project_ids).order_by("pk").values_list(
            "pk", "version", "status", "archived_at", "risk", "name")
        fp.append(("project", tuple(projects)))
    meeting_ids = set(state.get("meetings") or [])
    meeting_ids.update(m["id"] for m in state.get("meeting_list") or [])
    if meeting_ids:
        mrows = list(
            Meeting.objects.filter(pk__in=meeting_ids, voided_at__isnull=True)
            .order_by("pk")
            .values_list("pk", "version", "status", "title")
        )
        fp.append(("meetings", tuple(mrows), len(meeting_ids)))
    task_refs = state.get("tasks") or []
    if task_refs:
        todo_ids = [pk for kind, pk, _ in task_refs if kind == "todo"]
        fix_ids = [pk for kind, pk, _ in task_refs if kind != "todo"]
        if todo_ids:
            trows = list(Todo.objects.filter(pk__in=todo_ids, deleted=False, milestone__project__deleted_at__isnull=True)
                         .order_by("pk").values_list("pk", "version", "status", "assignee_id"))
            fp.append(("todos", tuple(trows)))
        if fix_ids:
            frows = list(RemediationTask.objects.filter(pk__in=fix_ids).order_by("pk").values_list("pk", "version", "done", "assignee_id"))
            fp.append(("fixes", tuple(frows)))
    return tuple(fp)


def answer(request, data, cfg, context, history, chat_history, private, *, on_stage=None, on_delta=None):
    """Run the offline tools only. Online turns are handled by assistant_loop."""
    question = data["question"].strip()
    bound = planner.binding(request.user, cfg, private)
    state = planner.resume(data, bound)
    if planner.use_existing(question, history, chat_history, state):
        return None
    tool = planner.local_intent(question, state)
    selection = ""
    if not tool and state.get("ids") and not planner.TOPIC_QUERY.search(question):
        if knowledge.title_matches(request.user, state["ids"], question):
            tool, selection = "analyze", question
    if not tool and not re.search(r"我|本人|自己", question) and re.search(r"待办|任务|逾期|阻塞|整改", question):
        person, candidates = entities.resolve_person(question)
        if person is not None or candidates:
            tool = "tasks"
    if not tool:
        if not state or planner.TOPIC_QUERY.search(question) or re.search(r"换个话题|不聊这个|另一个问题", question):
            return None
        if (assistant_workload.intent(question) or assistant_reports.report_topic(question)
                or assistant_workload.followup(question, history) != question):
            return None
        if assistant._site_question(question, context):
            if not planner.needs_interpretation(question):
                return None
        elif chat_history and not re.search(r"大伙|咱们|分享|沉淀|超期|团队|项目|待办|工作|周会|任务", question):
            return None
        tool = "analyze"

    plan = {"tool": tool}
    if selection:
        plan["keyword"] = selection
    _emit(on_stage, STAGE_LABELS.get(tool, "正在查阅站内记录…"))
    result = dispatch(request.user, question, context, state, plan)
    if tool == "notes" and planner.ANALYSIS.search(question) and result.get("state", {}).get("ids"):
        state = result["state"]
        tool = "analyze"
        _emit(on_stage, "正在阅读匹配经验并整理分析…")
        result = dispatch(request.user, question, context, state, {"tool": tool})
    result["kind"] = "site"
    result["mode"] = "offline"
    result.pop("_evidence", None)
    result.pop("_draft_meta", None)
    if "draft" in result:
        for key in ("title", "text", "progress", "risk", "plans"):
            if isinstance(result["draft"].get(key), str):
                result["draft"][key] = assistant.sanitize_text(result["draft"][key])
    result["agent"] = {
        "tool": tool,
        "label": result.pop("label", planner.TOOLS[tool]),
        "scope": assistant._clip(result.pop("scope", "全站"), 100),
        "planned": False,
        "analyzed": False,
        "tools_used": [{
            "tool": tool,
            "label": planner.TOOLS.get(tool, tool),
            "scope": "",
            "count": len(result.get("citations") or []),
            "status": "ok",
        }],
    }
    result["answer"] = assistant.sanitize_text(result["answer"])
    next_state = result.pop("state", {})
    if next_state:
        result["context_token"] = planner.remember(request.user, cfg, private, next_state)
    result["model_id"] = "local"
    verify_session(request)
    return result
