from collections import defaultdict
from datetime import timedelta
from io import BytesIO

from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import get_conditional_response, set_response_etag
from docx import Document

from .http import (
    Problem,
    audit,
    boolean,
    choice,
    dates,
    datetime_field,
    endpoint,
    integer,
    manager,
    people,
    permit,
    positive_query_int,
    require,
    save_change,
    stamp,
    text_field,
    version,
)
from .models import Conclusion, CopiedReport, Meeting, MeetingDeletion, MinutesRevision, Project, ProjectEvent, Report
from .projects import can_manage_project
from .read import (
    agenda_event_ids,
    meeting_detail,
    meeting_json,
    meeting_projects,
    stats,
    username_prefetch,
)
from .summaries import copy_to_meeting


def fields(m, data):
    m.kind = choice(data, "kind", m.kind, ("week", "month"))
    dates(m, data, mandatory=True)
    default = ("周例会" if m.kind == "week" else "月度会议") + " " + str(m.start_date)
    m.title = text_field(data, "title", m.title or default, 100, True)
    m.place = text_field(data, "place", m.place, 100)
    if "scheduled_at" in data:
        m.scheduled_at = datetime_field(data["scheduled_at"], "会议时间无效")


def can_host(user, meeting):
    return manager(user) or meeting.host_id == user.pk


def can_void(user, meeting):
    return manager(user) or (meeting.host_id == user.pk and meeting.status == "draft")


def meeting_list(request):
    params = request.GET
    voided = choice(params, "voided", "0", ("0", "1")) == "1"
    rows = (
        Meeting.objects.filter(voided_at__isnull=not voided)
        .defer("snapshot", "agenda", "excluded_ids")
        .select_related("host")
        .prefetch_related(username_prefetch("attendees"))
        .order_by("-start_date", "-pk")
    )
    if voided:
        rows = rows.order_by("-voided_at", "-pk")
        if not manager(request.user):
            rows = rows.filter(host=request.user)
    if "page" not in params:
        return [meeting_json(m) for m in rows]

    page_number = positive_query_int(params["page"], "page")
    size = positive_query_int(params.get("page_size", "15"), "page_size")
    require(size <= 100, "每页最多 100 场会议")
    kind = choice(params, "kind", "", ("", "week", "month"))
    status = choice(params, "status", "", ("", "draft", "locked", "live", "ended"))
    span = choice(params, "range", "all", ("all", "recent3m", "thisMonth"))
    if status:
        rows = rows.filter(status=status)
    if span != "all":
        today = timezone.localdate()
        rows = rows.filter(
            end_date__gte=today - timedelta(days=92) if span == "recent3m" else today.replace(day=1)
        )
    term = params.get("q", "").strip()
    if term:
        rows = rows.filter(
            Q(title__icontains=term)
            | Q(place__icontains=term)
            | Q(host__username__icontains=term)
            | Q(host__first_name__icontains=term)
            | Q(start_date__icontains=term)
            | Q(end_date__icontains=term)
        )
    counts = {"week": 0, "month": 0}
    counts.update(dict(rows.order_by().values_list("kind").annotate(n=Count("pk"))))
    counts["all"] = counts["week"] + counts["month"]
    total = counts[kind or "all"]
    page_number = min(page_number, max(1, (total + size - 1) // size))
    start = (page_number - 1) * size
    if kind:
        rows = rows.filter(kind=kind)
    return {
        "items": [meeting_json(m) for m in rows[start : start + size]],
        "total": total,
        "page": page_number,
        "page_size": size,
        "kind_counts": counts,
    }


@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def meetings(request, data, pk=None):
    if request.method == "GET":
        if pk:
            detail = meeting_detail(Meeting.objects.get(pk=pk, voided_at__isnull=True))
            # 待办变更不会递增会议版本。按实际可见内容校验，未变化时免传整份议程。
            response = set_response_etag(JsonResponse(detail, json_dumps_params={"ensure_ascii": False}))
            return get_conditional_response(request, etag=response["ETag"], response=response)
        return meeting_list(request)
    require((request.method == "POST") == (pk is None), "无效路径", 405)
    if request.method == "DELETE":
        m = Meeting.objects.select_for_update().get(pk=pk)
        permit(request.user.effective_role == "admin" or m.host_id == request.user.pk)
        version(m, data)
        before = {"title": m.title, "status": m.status, "voided_at": stamp(m.voided_at)}
        # r12 also hides this meeting from its active list on a code rollback.
        m.voided_at = m.voided_at or timezone.now()
        m.version += 1
        m.save(update_fields=["voided_at", "version"])
        MeetingDeletion.objects.create(meeting=m)
        audit(request.user, "delete", m, before=before)
        return None, 204
    m = (
        Meeting.objects.select_for_update().get(pk=pk, voided_at__isnull=True)
        if pk
        else Meeting(host=request.user)
    )
    if pk:
        permit(can_host(request.user, m))
        version(m, data)
        require(m.status == "draft", "仅筹备中的会议可修改", 409)
    before = meeting_json(m) if pk else None
    fields(m, data)
    if pk:
        save_change(m)
    else:
        m.save()
    if "attendees" in data or not pk:
        attendees = people(data.get("attendees"))
        if request.user.effective_role != "admin" and any(u.username == "admin" for u in attendees):
            require(pk and m.attendees.filter(username="admin").exists(), "不能选择内置管理员", 403)
        m.attendees.set(attendees)
    if "summary_ids" in data:
        require(not pk, "仅建会时可以复制总结")
        copy_to_meeting(m, data["summary_ids"])
    # Apply the host's ordering after copying summaries. A stale selection
    # rolls back the whole draft instead of leaving an automatic agenda.
    if "initial_agenda" in data:
        agenda = data["initial_agenda"]
        require(not pk and isinstance(agenda, dict), "初始议程仅在建会时可填写，请检查议程格式")
        edit_agenda(m, agenda)
        m.save(update_fields=["agenda", "excluded_ids"])
    if not pk and data.get("start_immediately"):
        require(boolean(data["start_immediately"], "start_immediately"), "start_immediately 无效")
        _freeze_agenda(m)
        m.status = "live"
        m.save(update_fields=["agenda", "current_project_id", "status"])
    audit(request.user, "update" if pk else "create", m, before=before, after=meeting_json(m))
    detail = meeting_detail(m)
    if "initial_agenda" in data:
        detail["initial_agenda_saved"] = True
    return detail, 200 if pk else 201


@endpoint("GET")
@transaction.atomic
def preview(request, data):
    m = Meeting(kind="week")
    fields(m, request.GET)
    rows = meeting_projects(m)
    return {"projects": rows, "stats": stats([t for p in rows for t in p["todos"]])}


def edit_agenda(m, data):
    items, excluded = data.get("items"), data.get("excluded_ids", [])
    require(isinstance(items, list) and isinstance(excluded, list), "议程应为列表")
    selected = []
    previous = agenda_event_ids(m)
    supplied = set()
    for row in items:
        require(isinstance(row, dict), "无效议程")
        pid = integer(row.get("project_id"), "project_id")
        minutes = integer(row.get("minutes", 5), "minutes")
        require(
            5 <= minutes <= 60 and minutes % 5 == 0,
            "议程用时应为 5 到 60 分钟的 5 的倍数",
        )
        entry = {"project_id": pid, "minutes": minutes}
        if "event_ids" in row:
            supplied.add(pid)
            raw_ev_ids = row.get("event_ids")
            require(isinstance(raw_ev_ids, list), "事件选择列表格式无效")
            ev_ids = list(dict.fromkeys(integer(eid, "event_id") for eid in raw_ev_ids))
            if ev_ids:
                entry["event_ids"] = ev_ids
        selected.append(entry)
    ids = [r["project_id"] for r in selected] + [
        integer(x, "excluded_ids") for x in excluded
    ]
    locked_projects = {
        p.pk: p
        for p in Project.objects.select_for_update().select_related("group").filter(pk__in=ids)
    }
    require(
        len(set(ids)) == len(ids) and len(locked_projects) == len(ids),
        "议程含无效或重复项目",
    )
    requested = {}
    for entry in selected:
        pid = entry["project_id"]
        proj = locked_projects[pid]
        is_event = proj.group_id and proj.group.kind == "events"
        if entry.get("event_ids"):
            require(is_event, "仅事件维护类项目支持指定事件")
            requested[pid] = entry["event_ids"]
        elif is_event and pid in previous and pid not in supplied:
            # An unrelated duration/order edit must not clear a missing selection.
            # Only an explicit [] opts back into the automatic period.
            entry["event_ids"] = previous[pid]
    if requested:
        kept = valid_agenda_events(requested)
        require(kept == requested, "议程包含无效或不属于该项目的事件")
    m.agenda, m.excluded_ids = selected, excluded


def valid_agenda_events(selections):
    """Validate project/event pairs in one query while holding project locks."""
    if not selections:
        return {}
    all_ids = {eid for ids in selections.values() for eid in ids}
    pairs = set(ProjectEvent.objects.select_for_update().filter(
        project_id__in=selections, pk__in=all_ids,
    ).values_list("project_id", "pk"))
    return {pid: [eid for eid in ids if (pid, eid) in pairs] for pid, ids in selections.items()}


def save_report(user, meeting, data):
    project = Project.objects.select_for_update().get(pk=integer(data.get("project_id"), "project_id"))
    live_host = meeting.status == "live" and meeting.host_id == user.pk
    permit(can_manage_project(user, project) or live_host)
    if meeting.status != "draft":
        require(any(row["project_id"] == project.pk for row in meeting.agenda), "项目未列入本场议程")

    # The project row serializes first writes across meetings, including when no Report exists yet.
    period = dict(project=project, kind=meeting.kind, start_date=meeting.start_date, end_date=meeting.end_date)
    report = CopiedReport.objects.select_for_update().filter(meeting=meeting, project=project).first()
    if report is None:
        report = Report.objects.select_for_update().filter(**period).first()
    base_version = data.get("report_version", 0)
    require(type(base_version) is int and base_version == (report.version if report else 0),
            "本周期项目汇报已更新，请核对新内容后再提交", 409)
    before = {
        "progress": report.progress if report else "",
        "risk": report.risk if report else "",
        "plans": (report.plans or "") if report else "",
        "submitted": report.submitted if report else False,
    }
    after = {
        "progress": text_field(data, "progress", before["progress"], limit=5000),
        "risk": text_field(data, "risk", before["risk"], limit=5000),
        "plans": text_field(data, "plans", before["plans"], limit=5000),
        "submitted": boolean(data.get("submitted", before["submitted"]), "submitted"),
    }
    if before != after:
        if report is None:
            Report.objects.create(**period, **after)
        else:
            report.progress = after["progress"]
            report.risk = after["risk"]
            report.plans = after["plans"]
            report.submitted = after["submitted"]
            save_change(report)
        if before["submitted"] or after["submitted"]:
            audit(user, "report", meeting, before={"project_id": project.pk, **before},
                  after={"project_id": project.pk, **after})
    if "conclusion" in data:
        conclusion = text_field(data, "conclusion")
        rows = Conclusion.objects.filter(project=project, meeting=meeting)
        previous = rows.values_list("text", flat=True).first() or ""
        if conclusion != previous:
            require(conclusion or not rows.filter(links__isnull=False).exists(),
                    "请先解除执行任务关联，再清空会议结论", 409)
            Conclusion.objects.update_or_create(project=project, meeting=meeting, defaults={"text": conclusion})
            audit(user, "conclusion", meeting, before={"project_id": project.pk, "conclusion": previous},
                  after={"project_id": project.pk, "conclusion": conclusion})


def _freeze_agenda(m):
    """Validate and freeze the meeting agenda in-place before locking or direct starting."""
    locked_at = stamp(timezone.now())
    rows = meeting_projects(m)
    ids = [p["id"] for p in rows]
    locked_projects = {
        p.pk: p
        for p in Project.objects.select_for_update().select_related("group").filter(pk__in=ids)
    }
    require(len(locked_projects) == len(ids), "项目状态已变化，请刷新", 409)
    require(rows, "议程为空，请先加入项目")
    surviving_events = valid_agenda_events({
        pid: ev_ids for pid, ev_ids in agenda_event_ids(m).items()
        if (proj := locked_projects.get(pid)) and proj.group_id and proj.group.kind == "events"
    })
    for pid, remaining in surviving_events.items():
        require(remaining, f"「{locked_projects[pid].name}」指定事件已全部失效，请重新指定或确认按周期自动拉取", 409)
    m.agenda = [
        {
            "project_id": p["id"],
            "minutes": p["minutes"],
            "locked_at": locked_at,
            **({"event_ids": surviving_events[p["id"]]} if p["id"] in surviving_events else {}),
        }
        for p in rows
    ]
    m.current_project_id = rows[0]["id"]


@endpoint("POST")
@transaction.atomic
def action(request, data, pk, op):
    meetings = Meeting.objects.select_for_update()
    if op in ("void", "restore"):
        m = meetings.defer("snapshot", "agenda", "excluded_ids").get(pk=pk)
        permit(can_void(request.user, m))
        version(m, data)
        require((m.voided_at is None) == (op == "void"), "会议记录状态已变更，请刷新", 409)
        if op == "restore" and m.status != "ended":
            ids = {row["project_id"] for row in m.agenda}
            require(len(list(Project.objects.select_for_update().filter(pk__in=ids).values_list("pk", flat=True))) == len(ids),
                    "议程中有已删除项目，请先恢复项目", 409)
        before = {"title": m.title, "status": m.status, "voided_at": stamp(m.voided_at)}
        m.voided_at = timezone.now() if op == "void" else None
        m.version += 1
        m.save(update_fields=["voided_at", "version"])
        audit(request.user, op, m, before=before, after={**before, "voided_at": stamp(m.voided_at)})
        return meeting_json(m)
    m = meetings.get(pk=pk, voided_at__isnull=True)
    if op != "report":
        permit(can_host(request.user, m))
    version(m, data)
    require(m.status != "ended", "会议已结束", 409)
    initial_status = m.status
    if op == "agenda":
        require(m.status == "draft", "会议已开始，议程顺序已固定", 409)
        edit_agenda(m, data)
    elif op == "lock":
        require(m.status == "draft", "会议状态不支持锁定", 409)
        _freeze_agenda(m)
        m.status = "locked"
    elif op == "start":
        require(m.status in ("draft", "locked"), "当前会议状态不支持开始会议", 409)
        if m.status == "draft":
            _freeze_agenda(m)
        m.status = "live"
    elif op == "present":
        require(m.status in ("locked", "live"), "请先开始会议", 409)
        pid = integer(data.get("project_id"), "project_id")
        require(any(r["project_id"] == pid for r in m.agenda), "请选择议程内项目")
        m.current_project_id = pid
    elif op == "report":
        save_report(request.user, m, data)
    elif op == "end":
        require(m.status == "live", "仅进行中的会议可结束", 409)
        frozen = meeting_detail(m, include_execution=False)
        m.status, m.ended_at = "ended", timezone.now()
        frozen.update(
            status="ended", version=m.version + 1, ended_at=m.ended_at.isoformat()
        )
        m.snapshot = frozen
    else:
        raise Problem("无效的会议操作", 404)
    save_change(m)
    if op in ("lock", "start", "end"):
        snapshot = {"status": m.status}
        if op == "lock" or (op == "start" and initial_status == "draft"):
            snapshot["agenda"] = m.agenda
        audit(request.user, op, m, before={"status": initial_status}, after=snapshot)
    return meeting_detail(m)


def minutes_sections(detail, edition, *, by_stage=False):
    """Use the frozen edition for both official minutes and the grouped writing view."""
    st = detail["stats"]
    items = [
        {
            "heading": "会议概况",
            "lines": [
                detail["start_date"] + " 至 " + detail["end_date"],
                f"{len(detail['projects'])} 个项目，{st['total']} 条待办，已完成 {st['done']}，逾期 {st['overdue']}，阻塞 {st['blocked']}。",
            ],
        }
    ]
    review = detail["review"]["items"]
    if review:
        items.append(
            {
                "heading": "上期遗留回顾",
                "lines": [
                    t["title"] + " · " + status_name(t["current_status"])
                    for t in review
                ],
            }
        )
    grouped = defaultdict(list)
    shared_tasks = set()
    for p in detail["projects"]:
        report = p["report"]
        stages = {}
        lines = [
            label + content
            for label, content in (
                ("进展　", report["progress"]),
                ("风险　", report["risk"]),
                ("后续计划　", report.get("plans", "")),
                ("会议结论　", report["conclusion"]),
            )
            if content
        ]
        for index, ev in enumerate(p.get("meeting_events", [])):
            label = " · ".join(filter(None, [ev["jira_key"], ev["title"]]))
            event_lines = lines
            description = " · ".join(["、".join(ev["reasons"]), f"整改待办 {ev['done']}/{ev['total']}"])
            if by_stage:
                event_lines = stages.setdefault(("event", index, ev["title"]), [])
                event_lines.append(" ｜ ".join(filter(None, [ev["jira_key"], description])))
            else:
                event_lines.append(label + " · " + description)
            if edition == "km":
                for key, heading in (("short_plan", "短期方案"), ("long_plan", "长期方案")):
                    if ev[key]:
                        event_lines.append(f"{heading}　{ev[key]}")
            for task in ev["tasks"]:
                plan = "短期" if task["plan"] == "short" else "长期"
                status = "已完成" if task["done"] else "未完成"
                line = f"{plan} · {task['title']} · {status}"
                if task["due_date"]:
                    line += " · 截止 " + task["due_date"]
                if task["block_reason"] and not task["done"]:
                    line += " · 阻塞：" + task["block_reason"]
                if by_stage and (edition == "km" or task["id"] not in shared_tasks):
                    tasks = event_lines if edition == "km" else stages.setdefault(("action", index, ev["title"]), [])
                    tasks.append(line + " ｜ " + (task["assignee_name"] or task["assignee"]))
                    shared_tasks.add(task["id"])
                elif edition == "km":
                    event_lines.append(line + " · " + task["assignee_name"])
                elif task["id"] not in shared_tasks:
                    grouped[(task["assignee"], task["assignee_name"])].append(label + " · " + line)
                    shared_tasks.add(task["id"])
        names = {str(m["id"]): m["title"] for m in p.get("milestones", [])} if by_stage else {}
        for t in p["todos"]:
            line = f"{t['title']} · {status_name(t['status'])}"
            if t["end_date"]:
                line += " · 截止 " + t["end_date"]
            if t["overdue"]:
                line += " · 逾期"
            if t["block_reason"] and t["status"] != "done":
                line += " · 阻塞：" + t["block_reason"]
            name = t["assignee_name"] or t["assignee"]
            if by_stage:
                mid = str(t.get("milestone_id"))
                stages.setdefault(("task", mid, names.get(mid, "项目待办")), []).append(line + " ｜ " + name)
                continue
            grouped[(t["assignee"], name)].append(p["name"] + " · " + line)
            if edition == "km":
                lines.append(line + " · " + name)
        if lines or (edition == "km" and not stages):
            items.append({"heading": p["name"], "lines": lines or ["本期无汇报"]})
            if by_stage:
                items[-1]["project_id"] = p["id"]
        for (kind, pk, name), entries in stages.items():
            items.append({"heading": p["name"], "stage": name, "project_id": p["id"], "stage_id": (kind, pk),
                          "lines": entries, "execution": edition == "execution" and kind in ("task", "action")})
    if edition == "execution":
        items += [
            {"heading": name + "的待办", "lines": rows}
            for (_, name), rows in grouped.items()
        ]
    return items


def status_name(state):
    return {
        "open": "未开始",
        "doing": "进行中",
        "done": "已完成",
        "deleted": "已删除",
    }.get(state, state)


def revision_sections(data):
    sections = data.get("sections")
    require(isinstance(sections, list) and sections, "纪要至少需要一个段落")
    cleaned = []
    for section in sections:
        require(isinstance(section, dict), "段落格式无效")
        heading = text_field(section, "heading", limit=255, required=True)
        lines = section.get("lines")
        require(isinstance(lines, list), "段落正文应为文本行列表")
        cleaned.append(
            {
                "heading": heading,
                "lines": [text_field({"正文": line}, "正文", limit=65535) for line in lines],
            }
        )
    return cleaned


def save_minutes_revision(user, m, edition, data):
    permit(manager(user))
    require(m.status == "ended" and m.snapshot, "仅可修订有正式纪要的已结束会议", 409)
    base = integer(data.get("base_revision"), "base_revision")
    latest = m.minutes_revisions.filter(edition=edition).order_by("-revision").first()
    require(base == (latest.revision if latest else 1), "纪要已有新版本，请核对最新版后再提交", 409)
    sections = revision_sections(data)
    old = latest.sections if latest else minutes_sections(m.snapshot, edition)
    if sections == old:
        return
    if latest is None:
        MinutesRevision.objects.create(
            meeting=m, edition=edition, revision=1, sections=old, at=m.ended_at
        )
    MinutesRevision.objects.create(
        meeting=m, edition=edition, revision=base + 1, sections=sections, editor=user, at=timezone.now()
    )
    audit(
        user,
        "minutes_revise",
        m,
        before={"edition": edition, "revision": base},
        after={"edition": edition, "revision": base + 1},
    )


@endpoint("GET PATCH")
@transaction.atomic
def minutes(request, data, pk):
    rows = Meeting.objects.filter(voided_at__isnull=True)
    write = request.method == "PATCH"
    m = (rows.select_for_update() if write else rows).get(pk=pk)
    edition = choice(request.GET, "edition", "execution", ("execution", "km"))
    if write:
        require(
            not any(key in request.GET for key in ("revision", "sections", "format")),
            "请提交完整的最新版纪要",
        )
        save_minutes_revision(request.user, m, edition, data)
    ended = m.status == "ended"
    revisions = m.minutes_revisions.filter(edition=edition)
    history = (
        [
            {"revision": n, "editor": editor, "at": stamp(at)}
            for n, editor, at in revisions.order_by("-revision").values_list(
                "revision", "editor__username", "at"
            )
        ]
        if ended
        else []
    )
    stored = bool(history)
    if ended and not stored:
        history = [{"revision": 1, "editor": None, "at": stamp(m.ended_at)}]
    newest = history[0]["revision"] if history else 0
    selected = (
        positive_query_int(request.GET["revision"], "revision") if "revision" in request.GET else newest
    )
    require(selected <= newest, "纪要版本不存在", 404)
    if stored:
        sections = revisions.values_list("sections", flat=True).get(revision=selected)
    else:
        detail = meeting_detail(m, include_execution=False)
        require(detail is not None, "未找到正式会议快照", 409)
        sections = minutes_sections(detail, edition)
    if "sections" in request.GET:
        raw = request.GET["sections"].split(",")
        require(
            all(x.isascii() and x.isdecimal() and len(x) <= 6 and int(x) < len(sections) for x in raw),
            "请选择有效纪要段落",
        )
        indices = {int(x) for x in raw}
        sections = [section for i, section in enumerate(sections) if i in indices]
    title = (m.snapshot["title"] if ended and m.snapshot else m.title) + (
        " · 执行版纪要" if edition == "execution" else " · KM 版纪要"
    )
    fmt = choice(request.GET, "format", "json", ("json", "docx"))
    if fmt == "json":
        return {
            "edition": edition,
            "title": title,
            "sections": sections,
            "revision": selected,
            "latest_revision": newest,
            "revisions": history,
            "can_revise": ended and manager(request.user),
        }
    require(m.status == "ended", "请先结束会议再导出", 409)
    doc = Document()
    doc.add_heading(title, 0)
    for section in sections:
        doc.add_heading(section["heading"], 1)
        for line in section["lines"]:
            doc.add_paragraph(line)
    output = BytesIO()
    doc.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    suffix = f"-v{selected}" if "revision" in request.GET or selected > 1 else ""
    response["Content-Disposition"] = f'attachment; filename="meeting-{pk}-{edition}{suffix}.docx"'
    return response
