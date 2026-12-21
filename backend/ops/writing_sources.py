"""Build writing material from authorized application records, never from other users' drafts."""
import re
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Case, When
from django.utils import timezone

from . import meetings, remediation, summary_push
from .assistant import _todo_route
from .http import choice, date_field, integer, manager, permit, require, text_field
from .models import Meeting, Milestone, Project, ProjectEvent, ProjectNote, ProjectSummary, SummaryPushRule
from .quarterly import SECTION_KEYS, allowed_projects
from .quarterly_data import (
    ProjectProgress, WorkPeriod, planning_text, project_breakdown, project_focus, project_label, quarterly_rows, work_counts,
)
from .read import meeting_detail
from .work_items import ARCHIVED, KIND_LABELS, due_soon, filtered_items, items_for
from .writing_briefs import dashboard_facts, meeting_outline, screen_totals, task_fields, task_heading, workbench_facts
from .writing_layout import (
    Heading, Outline, cite, delivery_line, group_text, item_line, metric, period_heading, risk_text,
)
from .writing_projects import current_counts, live_reviews, period_reviews
from .writing_templates import format_source

SCENES = {
    "summary": "工作总结", "quarterly": "季度总结", "workbench": "今日工作简报",
    "todos": "待办总结", "project": "项目进展分析", "progress": "项目周期总结",
    "analytics": "管理分析", "event": "事件复盘", "remediation": "整改进展",
    "agenda": "会前汇报", "minutes": "会议纪要", "conclusion": "会议行动项",
    "knowledge": "处理步骤", "handover": "项目交接", "jira": "Jira 工单描述",
    "screen": "运行态势", "push": "提醒文案",
}
PERIODS = {"day": "日报", "week": "周报", "month": "月报", "quarter": "季度总结", "year": "年度总结",
           "custom": "工作总结"}
STYLES = {"formal": "正式汇报", "brief": "简洁汇报", "detail": "详细工作总结", "review": "述职材料"}
ACTIONS = {"generate": "撰写总结", "shorten": "精简", "expand": "依据事实扩写", "polish": "润色",
           "formal": "改为正式汇报", "supplement": "对照事实补漏"}
SCOPES = {"personal": "个人", "project": "项目", "team": "团队"}
IDS = {"project_id", "meeting_id", "event_id", "todo_id", "task_id", "note_id", "rule_id", "revision"}
READ_SCENES = {"workbench", "todos", "project", "analytics", "screen", "handover", "agenda", "conclusion"}
SUMMARY_SCENES = {"summary", "quarterly", "progress"}
REVIEW_SCENES = SUMMARY_SCENES | {"screen", "analytics", "project", "todos"}
MEETING_SCENES = {"agenda", "minutes", "conclusion"}
PROJECT_SCENES = {"project", "progress", "event", "remediation", "handover"}


def options(data):
    fields = {"scene", "scope", "start_date", "end_date", "period", "style", "section",
              "action", "text", "filters", "edition", "layout",
              "draft_title", "draft_content", "note_ids", "draft_name", "draft_message", "custom_instruction"}
    require(set(data) <= fields | IDS, "不支持的写作参数")
    opt = {key: integer(data[key], key) for key in IDS if data.get(key) is not None}
    scene = choice(data, "scene", "", tuple(SCENES))
    if "layout" in data:
        require(scene in REVIEW_SCENES and data["layout"] == "projects", "不支持的总结布局")
    default = "project" if "project_id" in opt else "personal"
    scope = choice(data, "scope", default, tuple(SCOPES))
    period = choice(data, "period", "quarter" if scene == "quarterly" else "custom", tuple(PERIODS))
    start, end = date_field(data.get("start_date")), date_field(data.get("end_date"))
    if scene in SUMMARY_SCENES or start or end:
        require(start and end and start <= end and end < date.max, "请选择有效的周期")
        require(start <= timezone.localdate(), "尚未开始的周期无法总结")
    else:
        end = timezone.localdate()
        start = end
    if scene in SUMMARY_SCENES:
        require((scope == "project") == ("project_id" in opt), "请确认项目范围")
        require(scene != "quarterly" or scope != "team", "请选择个人或项目")
        require(not (set(opt) - {"project_id"}), "总结不接受额外对象")
    if scene in PROJECT_SCENES or scope == "project":
        require("project_id" in opt, "请选择项目")
    if data.get("custom_instruction") is not None:
        opt["custom_instruction"] = text_field(data, "custom_instruction", limit=500)
    if scene == "knowledge":
        raw_ids = data.get("note_ids")
        if raw_ids is not None:
            require(isinstance(raw_ids, list) and 1 <= len(raw_ids) <= 10, "多条经验融合需选择 1 至 10 条经验")
            opt["note_ids"] = list(dict.fromkeys(integer(nid, "note_ids") for nid in raw_ids))
        draft_title = text_field(data, "draft_title", limit=200) if data.get("draft_title") is not None else ""
        draft_content = text_field(data, "draft_content", limit=50000) if data.get("draft_content") is not None else ""
        if draft_title:
            opt["draft_title"] = draft_title
        if draft_content:
            opt["draft_content"] = draft_content
        has_single = "note_id" in opt
        has_multi = "note_ids" in opt
        has_draft = bool(draft_title or draft_content)
        if has_single:
            require("project_id" in opt, "请先选择一条项目经验")
            require(not has_multi, "请勿同时指定单条和多条经验")
        else:
            require(has_multi or has_draft, "请先选择经验或输入草稿内容")
    if scene == "push":
        draft_name = text_field(data, "draft_name", limit=80) if data.get("draft_name") is not None else ""
        draft_message = text_field(data, "draft_message", limit=500) if data.get("draft_message") is not None else ""
        if draft_name:
            opt["draft_name"] = draft_name
        if draft_message:
            opt["draft_message"] = draft_message
        require("rule_id" in opt or bool(draft_name or draft_message), "请选择推送规则或填写提醒草稿")
    if scene in MEETING_SCENES:
        require("meeting_id" in opt, "请选择会议")
        opt["edition"] = choice(data, "edition", "execution", ("execution", "km"))
    if scene in ("todos", "screen"):
        filters = data.get("filters", {})
        require(isinstance(filters, dict) and all(isinstance(v, str) for v in filters.values()), "筛选格式错误")
        opt["filters"] = filters
    if scene == "screen":
        require(set(filters) <= {"scope", "date_from", "date_to"}, "不支持的大屏筛选")
        default_screen = "meeting" if "meeting_id" in opt else "custom" if data.get("start_date") else "all"
        screen = choice(filters, "scope", default_screen, ("all", "active", "meeting", "custom"))
        require((screen == "meeting") == ("meeting_id" in opt), "请选择大屏会议")
        if screen == "custom":
            left = date_field(filters.get("date_from") or data.get("start_date"))
            right = date_field(filters.get("date_to") or data.get("end_date"))
            require(not left or not right or left <= right, "请核对大屏起止日期")
            opt["filters"] = {"scope": screen, "date_from": left, "date_to": right}
        else:
            require(not (filters.get("date_from") or filters.get("date_to") or data.get("start_date")), "请选择自定义日期")
            opt["filters"] = {"scope": screen}
    if scene == "todos":
        require(set(filters) <= {"scope", "project_id", "others_only", "kind", "priority", "archived", "assignee",
                                 "date_by", "date_from", "date_to", "status", "filter", "q"}, "不支持的待办筛选")
        require("scope" not in filters or scope != "personal" or filters["scope"] == "mine", "个人范围只统计本人待办")
    opt.update(scene=scene, scope=scope, period=period, start_date=start.isoformat(), end_date=end.isoformat(),
               style=choice(data, "style", "formal", tuple(STYLES)))
    if "layout" in data:
        opt["layout"] = data["layout"]
    return opt


def authorize(user, opt):
    scene = opt["scene"]
    permit(user.is_active and user.effective_role in ("member", "sre", "admin"))
    if (scene == "summary" and opt["scope"] == "team") or scene == "push":
        permit(manager(user))
    if scene in MEETING_SCENES or (scene == "screen" and opt.get("meeting_id")):
        require(Meeting.objects.filter(pk=opt["meeting_id"], voided_at__isnull=True).exists(), "会议已不可用", 404)
    if opt.get("note_id"):
        notes = ProjectNote.objects.filter(pk=opt["note_id"], deleted_at=None, project__deleted_at=None)
        if opt.get("project_id"):
            notes = notes.filter(project_id=opt["project_id"])
        require(notes.exists(), "所选经验不可用", 404)
    if opt.get("note_ids"):
        live = ProjectNote.objects.filter(pk__in=opt["note_ids"], deleted_at=None, project__deleted_at=None)
        if opt.get("project_id"):
            live = live.filter(project_id=opt["project_id"])
        require(live.count() == len(opt["note_ids"]), "部分所选经验不可用或已删除", 404)
    pid = opt.get("project_id")
    if pid:
        if scene in SUMMARY_SCENES:
            permit(allowed_projects(user).filter(pk=pid).exists())
        else:
            require(Project.objects.filter(pk=pid).exists(), "项目已不可用", 404)


def period_facts(doc, user, window, lines, groups):
    personal = doc["scope"] == "personal"
    pid = doc["project_id"]
    upcoming = []
    progress = {} if doc.get("layout") == "projects" else None
    rows, warnings, project = quarterly_rows(window, project_id=pid, person_id=user.pk if personal else None,
                                              upcoming=upcoming, progress=progress)
    doc["warnings"].extend(warnings)
    title = project.get("name") or SCOPES[doc["scope"]]
    if pid and not project.get("name"):
        title = Project.objects.values_list("name", flat=True).get(pk=pid)
        doc["warnings"].append("截至该周期未查到项目名称记录，标题沿用当前项目名。")
    doc["title"] = title + " · " + PERIODS[doc["period"]]
    totals = work_counts(rows, window)
    doc["project_rows"] = project_breakdown(rows, window)
    if any(len(row["projects"]) > 1 for row in rows):
        doc["warnings"].append("共享整改在关联项目分别列出，总计按事项去重。")
    for key, label in (("involved", "本期涉及"), ("carry", "上期结转"), ("created", "本期新增"),
                       ("completed", "完成"), ("open", "未完成"), ("late", "逾期"), ("blocked", "阻塞"),
                       ("fixes", "涉及整改"), ("future", "未来已排期")):
        metric(doc, key, label, totals[key])
    if totals["reopened"] or totals["unverified"]:
        doc["warnings"].append(f"跨期重开 {totals['reopened']} 项，创建时间无法核实 {totals['unverified']} 项。")
    if totals["involved"]:
        parts = [f"{'本期本人经办' if personal and progress is not None else '本期涉及'} {totals['involved']} 项"]
        if totals["completed"]:
            parts.append(f"完成 {totals['completed']} 项")
        if totals["open"]:
            parts.append(f"未完成 {totals['open']} 项")
        if totals["late"]:
            parts.append(f"逾期 {totals['late']} 项")
        if totals["blocked"]:
            parts.append(f"阻塞 {totals['blocked']} 项")
        overview = "，".join(parts) + "。"
    else:
        overview = f"{'本期本人暂无经办任务' if personal and progress is not None else '本期暂无涉及任务'}。"
    if totals["future"]:
        overview += f"另有 {totals['future']} 项已排期。"
    if progress is not None:
        if pid:
            progress.setdefault(pid, ProjectProgress(title))
        lines["overview"].append(overview)
    else:
        lines["overview"].append(overview + project_focus(doc["project_rows"]))
    for row in rows:
        name = project_label(row)
        route = f"/projects/{row['projects'][0]['id']}"
        if row["kind"] == "note":
            route += "?tab=board"
        elif row.get("milestone_id"):
            route = _todo_route(row["projects"][0]["id"], row["milestone_id"], int(row["id"].split("-")[1]))
        elif row.get("event_key"):
            route += "?tab=events"
        cite(doc, row["title"], " · ".join(filter(None, [name, row["status"], row["day"]])), route)
        if progress is None and row["kind"] != "future":
            groups.setdefault(period_heading(row), []).append(delivery_line(row, personal))
    risks = risk_text(rows, window.as_of, personal) if progress is None else ""
    plans = planning_text(rows, window, personal, doc["period"], upcoming) if progress is None else ""
    if risks:
        lines["risks"].append(risks)
    if plans:
        lines["plans"].append(plans)
    for stage in upcoming:
        cite(doc, stage["title"], stage["name"] + " · 后续里程碑",
             f"/projects/{stage['project_id']}?tab=milestones&ms={stage['id']}")
    reports = []
    # Never attribute teammates' project reports or personal writing to an individual.
    if not personal:
        summaries = ProjectSummary.objects.filter(
            project__deleted_at__isnull=True, start_date__gte=window.start, end_date__lte=window.as_of,
        ).select_related("project")
        if pid:
            summaries = summaries.filter(project_id=pid)
        if doc["scene"] == "progress":
            # Regenerating a project report must not append its own earlier prose.
            summaries = summaries.exclude(start_date=window.start, end_date=window.end)
        references = {"results": groups, "risks": {}, "plans": {}}
        for item in summaries.order_by("project_id", "start_date", "pk"):
            stage = f"{item.start_date} 至 {item.end_date} 项目原稿"
            heading = Heading(item.project.name, stage, (item.project_id,), ("report", item.pk))
            cite(doc, item.project.name, stage, f"/projects/{item.project_id}?tab=summaries")
            if progress is not None:
                reports.append((item.project_id, item.project.name, stage, item.progress, item.risk, item.plans))
                continue
            for field, text in (("results", item.progress), ("risks", item.risk), ("plans", item.plans)):
                if text:
                    references[field][heading] = [text]
        for field in ("risks", "plans"):
            if references[field]:
                lines[field].append(group_text(references[field]))
    if progress is not None:
        period_reviews(doc, lines, groups, progress, rows, upcoming, reports)
    return rows


def screen_matches(row, start, end):
    """Mirror the screen's delivery/overlap window, distinct from the todo date filter."""
    def local_day(value):
        return timezone.localdate(datetime.fromisoformat(value)) if value else None

    if not start and not end:
        return True
    start, end = start or date.min, end or date.max
    due = date_field(row.get("end_date") or row.get("due_date"))
    if row["status"] == "done":
        completed = local_day(row.get("completed_at")) or due
        return bool(completed and start <= completed <= end)
    planned = date_field(row.get("start_date"))
    if not planned and not due:
        return not row.get("created_at") or local_day(row["created_at"]) <= end
    return (not planned or planned <= end) and (not due or due >= start)


def screen_items(doc, user, opt, lines, reviews=None):
    pid, filters = opt.get("project_id"), opt["filters"]
    projects = Project.objects.all()
    if filters["scope"] != "all":
        projects = projects.filter(status="active", archived_at=None)
    archived = False
    if pid:
        project = projects.get(pk=pid)
        archived = bool(project.archived_at or project.status in ("completed", "paused"))
        cite(doc, project.name, "当前汇报项目", f"/projects/{pid}")
        lines["overview"].append(project.name)
    left, right = filters.get("date_from"), filters.get("date_to")
    if left or right:
        doc.update(start_date=left.isoformat() if left else "", end_date=right.isoformat() if right else "")
        lines["overview"].append(f"大屏筛选 {left or '不限'} 至 {right or '不限'}，已完成按完成日，在办按排期交集。")
    names = {pid: project.name} if pid else dict(projects.exclude(ARCHIVED).order_by("pk").values_list("pk", "name"))
    rows = [row for row in items_for(user, scope="all", archived=archived, project_ids=list(names))
            if screen_matches(row, left, right)]
    if reviews is not None:
        if left or right:
            hits = {pk for row in rows for pk in row["project_ids"]}
            names = {pk: name for pk, name in names.items() if pk in hits or pk == pid}
            live_reviews(reviews, names, rows, "筛选完成度", overall=current_counts(user, names))
        else:
            live_reviews(reviews, names, rows)
    return rows


def todo_facts(doc, user, opt, lines, outline, reviews=None):
    pid = opt.get("project_id")
    if opt["scene"] == "todos":
        params = dict(opt["filters"])
        params.setdefault("scope", "mine" if opt["scope"] == "personal" else "team")
        if params.get("date_from") or params.get("date_to"):
            doc.update(start_date=params.get("date_from", ""), end_date=params.get("date_to", ""))
    else:
        params = {"scope": "all"}
        if pid and Project.objects.filter(ARCHIVED, pk=pid).exists():
            params["archived"] = "1"
    if pid:
        params["project_id"] = str(pid)
    if opt["scene"] == "jira":
        require(bool(opt.get("todo_id")) != bool(opt.get("task_id")), "请选择一个待办")
        params["kind"] = "todo" if "todo_id" in opt else "all"
    rows = screen_items(doc, user, opt, lines, reviews) if opt["scene"] == "screen" else list(filtered_items(user, params))
    if opt.get("todo_id"):
        rows = [r for r in rows if r["item_kind"] == "todo" and r["id"] == opt["todo_id"]]
    if opt.get("task_id"):
        rows = [r for r in rows if r["item_kind"] != "todo" and r["id"] == opt["task_id"]]
    if opt.get("event_id"):
        rows = [r for r in rows if r["event_id"] == opt["event_id"]]
    if opt["scene"] in ("event", "remediation"):
        rows = [r for r in rows if r["item_kind"] != "todo"]
    if opt["scene"] == "jira":
        require(len(rows) == 1, "待办已不存在或所属项目不匹配", 404)
        permit(rows[0]["can_create_jira"] or rows[0]["can_edit"] or rows[0]["assignee"] == user.username)
    today = timezone.localdate()
    scene = opt["scene"]
    if reviews is not None and scene in ("todos", "project"):
        names = {pk: name for row in rows for pk, name in zip(row["project_ids"], row["project_names"])}
        if scene == "project":
            names.setdefault(pid, Project.objects.values_list("name", flat=True).get(pk=pid))
            live_reviews(reviews, names, rows)
        else:
            live_reviews(reviews, names, rows, "筛选完成度", overall=current_counts(user, names))
    if scene == "screen":
        screen_totals(doc, lines, rows)
    elif scene == "handover":
        rows = [row for row in rows if row["status"] != "done"]
        lines["overview"].append(f"待接手事项 {len(rows)} 项。")
    else:
        done = sum(r["status"] == "done" for r in rows)
        open_rows = [r for r in rows if r["status"] != "done"]
        late = sum(r["overdue"] for r in rows)
        soon = sum(due_soon(r, today) for r in open_rows)
        blocks = sum(bool(r.get("block_reason")) for r in open_rows)
        unscheduled = sum(not r.get("end_date") for r in open_rows)
        rate = round((done / len(rows)) * 100) if rows else 0
        if scene == "project" and pid:
            proj = Project.objects.filter(pk=pid).select_related("group").first()
            is_events_proj = bool(proj and proj.group_id and proj.group.kind == "events")
            if is_events_proj:
                ev_list = list(
                    ProjectEvent.objects.filter(project_id=pid).select_related("incident__remediation", "private_remediation")
                )
                stage_counts = {"draft": 0, "sre_approved": 0, "ai_checked": 0, "published": 0}
                for ev in ev_list:
                    case = getattr(ev.incident, "remediation", None) if ev.incident_id else getattr(ev, "private_remediation", None)
                    st = (case.report_stage if case and case.report_stage else "draft")
                    stage_counts[st] = stage_counts.get(st, 0) + 1
                metric(doc, "events", "收录事件", len(ev_list))
            else:
                ms_list = list(Milestone.objects.filter(project_id=pid, deleted=False).order_by("order", "pk"))
                by_ms = {}
                for r in rows:
                    if r.get("item_kind") == "todo" and r.get("milestone_id"):
                        by_ms.setdefault(r["milestone_id"], []).append(r)
                ms_done = ms_late = ms_soon = 0
                soon_limit = (today + timedelta(days=3)).isoformat()
                for m in ms_list:
                    m_rows = by_ms.get(m.pk, [])
                    m_completed = bool(m_rows) and all(r["status"] == "done" for r in m_rows)
                    if m_completed:
                        ms_done += 1
                    else:
                        if (m.end_date and m.end_date < today) or any(r["overdue"] for r in m_rows):
                            ms_late += 1
                        elif m.end_date and today.isoformat() <= m.end_date.isoformat() <= soon_limit:
                            ms_soon += 1
                metric(doc, "milestones", "里程碑", len(ms_list))
        for key, label, count in (("total", "待办总数" if scene == "project" else "筛选命中", len(rows)),
                                  ("completed", "已完成", done),
                                  ("open", "未完成", len(open_rows)),
                                  ("due_soon", "临期(3日内)", soon),
                                  ("late", "逾期", late),
                                  ("blocked", "阻塞", blocks)):
            if scene != "project" and key in ("due_soon", "blocked"):
                continue
            metric(doc, key, label, count)
        summary = f"待办共 {len(rows)} 项，已完成 {done} 项（完成率 {rate}%），未完成 {len(open_rows)} 项"
        detail_bits = [f"临期（3日内）{soon} 项", f"逾期 {late} 项", f"阻塞 {blocks} 项"]
        if unscheduled:
            detail_bits.append(f"未排期 {unscheduled} 项")
        if scene == "project" and pid:
            if is_events_proj:
                lines["overview"].append(
                    f"生产事件共 {len(ev_list)} 起（已输出正式报告 {stage_counts['published']} 起，"
                    f"待群体评审 {stage_counts['ai_checked']} 起，草稿/复核中 {stage_counts['draft'] + stage_counts['sre_approved']} 起）。"
                )
            else:
                ms_active = len(ms_list) - ms_done
                lines["overview"].append(
                    f"里程碑共 {len(ms_list)} 个（已完成 {ms_done} 个、推进中 {ms_active} 个，"
                    f"其中临期 {ms_soon} 个、逾期/含逾期任务 {ms_late} 个）。"
                )
            lines["overview"].append(f"{summary}；其中{'、'.join(detail_bits)}。")
            # Actionable best-practice recommendations
            advice = []
            if blocks:
                advice.append(f"优先排查并解除 {blocks} 项阻塞待办，避免连锁延期")
            if late:
                advice.append(f"立即逐项核查 {late} 项逾期待办并明确最新纠偏日期")
            if soon:
                advice.append(f"重点盯防未来 3 天内到期的 {soon} 项临期任务，提前确认交付物与验收条件")
            if unscheduled:
                advice.append(f"为 {unscheduled} 项未排期未完成任务补充计划截止日期，提升进度可预测性")
            if not advice:
                advice.append("当前整体节奏健康，建议按里程碑节点保持例行跟进并沉淀关键阶段经验")
            advice_line = "行动建议：" + "；".join(advice) + "。"
            lines["overview"].append(advice_line)
            lines["plans"].append(advice_line)
        else:
            if late or blocks:
                summary += f"；其中逾期 {late} 项，阻塞 {blocks} 项"
            lines["overview"].append(summary + "。")
    if scene in ("event", "remediation"):
        grouped = event_facts(doc, opt)
    for r in rows:
        route = _todo_route(r["project_id"], r["milestone_id"], r["id"]) if r["item_kind"] == "todo" else (
            f"/projects/{r['project_id']}?tab=events&event={r['event_id']}"
        )
        cite(doc, r["title"], "、".join(r["project_names"]) + " · " + KIND_LABELS[r["item_kind"]], route)
        fields = task_fields(r, today)
        heading = task_heading(r)
        if scene in READ_SCENES:
            outline.add(heading, r["title"], route, **fields)
            continue
        if scene == "jira":
            lines["overview"] = [r["title"]]
            lines["results"].append(r["description"] or r["title"])
            if r["status"] != "done" and (r["overdue"] or r["block_reason"]):
                lines["risks"].append(item_line(*fields["flags"], r["block_reason"]))
            lines["plans"].append(item_line(r["title"], fields["owner"], fields["status"],
                                            "截止 " + fields["due"] if fields["due"] else "", fields["detail"]))
            continue
        in_results = r["plan"] == "short" if scene == "remediation" else r["status"] == "done"
        section = "results" if in_results else "plans"
        grouped[section].setdefault(heading, []).append(item_line(
            r["title"], fields["owner"], fields["status"], "截止 " + fields["due"] if fields["due"] else "",
            *fields["flags"], fields["detail"],
        ))
        if r["status"] != "done" and (r["overdue"] or r["block_reason"]):
            grouped["risks"].setdefault(heading, []).append(item_line(r["title"], *fields["flags"], r["block_reason"]))
    if scene in ("event", "remediation"):
        for key, groups in grouped.items():
            if groups:
                lines[key].append(group_text(groups))


def meeting_facts(doc, opt, lines, outline, user, reviews=None):
    meeting = Meeting.objects.get(pk=opt["meeting_id"], voided_at__isnull=True)
    detail = meeting_detail(meeting, include_execution=opt["scene"] == "conclusion")
    route = f"/meetings/{meeting.pk}"
    doc.update(start_date=meeting.start_date.isoformat(), end_date=meeting.end_date.isoformat())
    lines["overview"].append(detail["title"])
    cite(doc, detail["title"], "会议议程与汇报", route)
    if opt["scene"] == "minutes" and meeting.status == "ended":
        edition = opt["edition"]
        revisions = meeting.minutes_revisions.filter(edition=edition).order_by("-revision")
        selected = opt.get("revision") or revisions.values_list("revision", flat=True).first() or 1
        sections = (meetings.minutes_sections(detail, edition, by_stage=True) if selected == 1
                    else revisions.get(revision=selected).sections)
        cite(doc, detail["title"], f"纪要 V{selected}", f"{route}/minutes?edition={edition}&revision={selected}")
        doc["revision"] = selected
        doc["edition"] = edition
        by_section = {key: {} for key in SECTION_KEYS}
        for part in sections:
            heading = part["heading"]
            group = Heading(heading, part.get("stage", ""), part.get("project_id"), part.get("stage_id"))
            for line in part["lines"]:
                if not line:
                    continue
                if heading == "会议概况":
                    key = "overview"
                elif line.startswith("风险　") or " · 阻塞：" in line or heading.startswith("风险"):
                    key = "risks"
                elif (part.get("execution") or line.startswith(("会议结论　", "后续计划　", "短期方案　", "长期方案　"))
                      or heading.endswith("的待办") or heading.startswith(("会议结论", "行动项", "后续计划"))):
                    key = "plans"
                else:
                    key = "results"
                by_section[key].setdefault(group, []).append(item_line(line))
        for key, groups in by_section.items():
            if groups:
                lines[key].append(group_text(groups))
        return
    projects = detail["projects"]
    if opt.get("project_id"):
        projects = [p for p in projects if str(p["id"]) == str(opt["project_id"])]
        require(projects, "该项目不在本次议程", 404)
    overall = None
    if reviews is not None and detail["status"] != "ended":
        overall = current_counts(user, [p["id"] for p in projects])
    meeting_outline(doc, projects, detail, route, lines, outline, reviews, overall)
    if opt["scene"] == "minutes":
        outline.finish(doc, lines)
        del doc["brief"], doc["outline"]


def event_facts(doc, opt):
    grouped = {key: {} for key in SECTION_KEYS}
    measures = opt["scene"] == "remediation"
    events = remediation.events_query().select_related("project").filter(project_id=opt["project_id"])
    if opt.get("event_id"):
        events = events.filter(pk=opt["event_id"])
    for event in events.order_by("-occurred_at", "pk"):
        cite(doc, event.title, "生产事件", f"/projects/{event.project_id}?tab=events&event={event.pk}")
        occurred = timezone.localtime(event.occurred_at).strftime("%Y-%m-%d %H:%M") if event.occurred_at else ""
        case = remediation.case_of(event)
        recovered = "已恢复" if remediation.is_recovered(event, case) else "暂无恢复记录"
        if case and case.recovered_at:
            recovered += " " + timezone.localtime(case.recovered_at).strftime("%Y-%m-%d %H:%M")
        heading = Heading(event.project.name, event.title, event.project_id, event.pk)
        grouped["overview"][heading] = [item_line(occurred, recovered, event.description)]
        if event.incident_id:
            incident = event.incident
            for label, value in (("影响范围", incident.affected_service), ("记录原因", incident.reason),
                                 ("处置过程", incident.handle_process)):
                if value:
                    key = "overview" if measures else "results"
                    grouped[key].setdefault(heading, []).append(item_line(label, value))
        if case:
            if case.short_plan:
                key = "results" if measures else "plans"
                grouped[key].setdefault(heading, []).append(item_line("短期整改", case.short_plan))
            if case.long_plan:
                grouped["plans"].setdefault(heading, []).append(item_line("长期整改", case.long_plan))
    if opt.get("event_id"):
        require(doc["citations"], "事件不存在", 404)
    return grouped


def handover_notes(doc, opt, project, lines, outline):
    notes = ProjectNote.objects.filter(project=project, deleted_at=None)
    if opt.get("note_id"):
        notes = notes.filter(pk=opt["note_id"])
    # Match the handover materials' reading order, even with many newer ordinary posts.
    required_first = Case(When(category="onboarding", then=0), default=1)
    notes = list(notes.order_by(required_first, "-pinned", "-updated_at", "pk")[:31])
    if len(notes) > 30:
        doc["warnings"].append("仅提炼交接必读、置顶优先的 30 条经验，其余内容请查看交接资料全文。")
    notes = notes[:30]
    priority = [note for note in notes if note.category == "onboarding" or note.pinned]
    lines["overview"].append(f"交接资料 {len(notes)} 条，必读或置顶 {len(priority)} 条。")
    for note in notes:
        route = f"/projects/{project.pk}?tab=board&noteId={note.pk}"
        label = "交接必读" if note.category == "onboarding" else "置顶经验" if note.pinned else "参考经验"
        outline.add(Heading(project.name, label, project.pk), note.title, route, detail=note.content)
        cite(doc, note.title, label, route)


def _split_note_body(content, lines):
    # Preserve source-defined lists, code fences and indentation as a unit, including copied commands.
    if re.search(r"(?m)^(?:\s*[\x60~]{3}|[ \t]+|[-*+#|] |\d+[.、])", content):
        lines["results"].append(content)
        return
    for paragraph in content.splitlines():
        text = paragraph.strip()
        if not text:
            continue
        if re.match(r"^(?:风险|注意(?:事项)?|易错点|禁忌)[：:]", text):
            lines["risks"].append(item_line(text))
        elif re.match(r"^(?:验证(?:方法|结果)?|复核|验收|回退)[：:]", text):
            lines["plans"].append(item_line(text))
        else:
            lines["results"].extend(item_line(part.strip()) for part in re.split(r"(?<=[。！？])", text)
                                    if part.strip())


def note_facts(doc, opt, lines):
    if opt.get("note_ids"):
        by_id = {
            n.pk: n for n in ProjectNote.objects.select_related("project").filter(
                pk__in=opt["note_ids"], deleted_at=None, project__deleted_at=None,
            )
        }
        ordered = [by_id[nid] for nid in opt["note_ids"] if nid in by_id]
        doc["title"] = opt.get("draft_title") or (
            ordered[0].title if len(ordered) == 1 else f"{ordered[0].title} 等 {len(ordered)} 篇经验融合"
        )
        lines["overview"].append(doc["title"])
        for note in ordered:
            cite(doc, note.title, note.project.name, f"/projects/{note.project_id}?tab=board&noteId={note.pk}")
            lines["results"].append(f"【{note.project.name} · {note.title}】\n{note.content}")
        return

    note = None
    if opt.get("note_id"):
        note = ProjectNote.objects.select_related("project").get(
            pk=opt["note_id"], project_id=opt["project_id"], deleted_at=None, project__deleted_at=None,
        )
    title = opt.get("draft_title") or (note.title if note else "未命名经验草稿")
    content = opt.get("draft_content") if "draft_content" in opt else (note.content if note else "")
    doc["title"] = title
    if note:
        cite(doc, note.title, note.project.name, f"/projects/{note.project_id}?tab=board&noteId={note.pk}")
    elif opt.get("project_id"):
        proj_name = Project.objects.values_list("name", flat=True).get(pk=opt["project_id"])
        cite(doc, title, f"{proj_name} · 当前草稿", f"/projects/{opt['project_id']}?tab=board")
    else:
        cite(doc, title, "当前草稿", "/knowledge")
    lines["overview"].append(title)
    if content:
        _split_note_body(content, lines)


@transaction.atomic
def material(user, opt, groups=None, *, return_rows=False):
    """Finish the repeatable-read snapshot before making any network request."""
    authorize(user, opt)
    scene = opt["scene"]
    if return_rows and scene not in SUMMARY_SCENES:
        raise ValueError("只有周期总结支持返回工作记录")
    window = WorkPeriod(date.fromisoformat(opt["start_date"]), date.fromisoformat(opt["end_date"]))
    doc = {key: opt[key] for key in ("scene", "scope", "style", "period", "start_date", "end_date")}
    doc.update(project_id=opt.get("project_id"), title=SCENES[scene], as_of=window.as_of.isoformat(),
               metrics=[], warnings=[], project_rows=[], citations=[], suggestions=[], mode="local")
    lines = {key: [] for key in SECTION_KEYS}
    outline = Outline()
    if groups is None:
        groups = {}
    reviews = None
    if opt.get("layout") == "projects":
        doc["layout"] = "projects"
        reviews = groups
    if scene in SUMMARY_SCENES:
        rows = period_facts(doc, user, window, lines, groups)
    elif scene in MEETING_SCENES or (scene == "screen" and opt.get("meeting_id")):
        meeting_facts(doc, opt, lines, outline, user, reviews)
    elif scene == "workbench":
        workbench_facts(doc, user, lines, outline)
    elif scene == "screen":
        if not opt.get("project_id") and opt["filters"]["scope"] == "all":
            dashboard_facts(doc, user, lines, outline)
        todo_facts(doc, user, opt, lines, outline, reviews)
    elif scene == "analytics":
        projects = dashboard_facts(doc, user, lines, outline)
        if reviews is not None:
            names = {p["id"]: p["name"] for p in projects}
            live_reviews(reviews, names, items_for(user, scope="all", project_ids=list(names)))
            for p in projects:
                for reason in p["health_reasons"]:
                    reviews[p["id"]].add("风险", reason)
    elif scene == "knowledge":
        note_facts(doc, opt, lines)
    elif scene == "push":
        if "rule_id" in opt:
            rule = SummaryPushRule.objects.get(pk=opt["rule_id"], deleted=False)
            preview, _ = summary_push.targets(rule, window.as_of)
            name = opt.get("draft_name") or rule.name
            message = opt.get("draft_message") or rule.message
            lines["overview"].append(name)
            doc.update(start_date=preview["start_date"], end_date=preview["end_date"])
            lines["results"].append(message)
            detail_lines = preview["content"].removeprefix(rule.message).strip().splitlines()
            lines["plans"].extend(detail_lines)
            lines["risks"].extend(preview["warnings"])
            cite(doc, name, "提醒预览", "/push")
        else:
            name = opt.get("draft_name") or "新建推送规则"
            message = opt.get("draft_message") or ""
            lines["overview"].append(name)
            if message:
                lines["results"].append(message)
            cite(doc, name, "规则草稿", "/push")
    else:
        if scene in ("project", "handover"):
            project = Project.objects.select_related("reporter").get(pk=opt["project_id"])
            lines["overview"].append(f"{project.name}，汇报人 {project.reporter.first_name or project.reporter.username}。")
            if scene == "handover":
                handover_notes(doc, opt, project, lines, outline)
            if project.risk:
                outline.add(Heading(project.name, "项目风险", project.pk), project.risk, f"/projects/{project.pk}",
                            section="risks", urgent=True)
            cite(doc, project.name, "项目详情", f"/projects/{project.pk}")
        todo_facts(doc, user, opt, lines, outline, reviews)
        if reviews is not None and scene == "project":
            reviews[project.pk].add("风险", project.risk)
    if scene in READ_SCENES:
        outline.finish(doc, lines)
    formatted = format_source(doc, lines, groups)
    return (formatted, rows) if return_rows else formatted
