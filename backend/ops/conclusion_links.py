"""Meeting requirements stay frozen. Only their execution state follows current tasks."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .http import audit, choice, endpoint, integer, permit, require, save_change, stamp, version
from .models import (
    Conclusion, ConclusionLink, Meeting, Milestone, Person, Project, RemediationTask, Todo,
)
from .projects import can_manage_project, is_live_host, write_todo
from .read import meeting_detail
from .remediation import events_query, identity, write_task


ITEM_KINDS = {"todo": "todo", "short": "short_remediation", "long": "long_remediation"}


def _on_agenda(meeting, project):
    # A nonempty conclusion already admits an active project to the draft's automatic agenda.
    return project.pk not in meeting.excluded_ids and (
        any(row["project_id"] == project.pk for row in meeting.agenda)
        or meeting.status == "draft" and project.status == "active"
    )


def _event_ids(project_ids, cases):
    incidents = {case.incident_id for case in cases if case.incident_id}
    manual = {case.manual_event_id for case in cases if case.manual_event_id}
    rows = events_query().filter(project_id__in=project_ids).filter(
        Q(incident_id__in=incidents) | Q(pk__in=manual)
    ).order_by().values_list("project_id", "incident_id", "pk")
    return {(pid, incident, None if incident else eid): eid for pid, incident, eid in rows}


def _event_id(events, project_id, case):
    return events.get((project_id, case.incident_id, case.manual_event_id))


def _current_rows(links):
    # Fetch only the referenced tasks, even for an ended meeting with a very large agenda.
    todos = Todo.objects.filter(
        pk__in={link.task_id for link in links if link.source == "todo"},
        deleted=False, milestone__deleted=False, milestone__project__deleted_at__isnull=True,
    ).select_related("assignee", "milestone").in_bulk()
    fixes = RemediationTask.objects.filter(
        pk__in={link.task_id for link in links if link.source != "todo"}
    ).select_related("assignee", "remediation", "jira").in_bulk()
    events = _event_ids({link.conclusion.project_id for link in links if link.source != "todo"},
                        [task.remediation for task in fixes.values()])
    return todos, fixes, events


def execution_rows(meeting):
    """Flat, current task data for this meeting's visible conclusions only."""
    if not meeting.pk or meeting.voided_at:
        return []
    links = list(ConclusionLink.objects.filter(
        conclusion__meeting=meeting, conclusion__meeting__deletion__isnull=True,
        conclusion__meeting__voided_at__isnull=True,
    ).select_related("conclusion__project").order_by("pk"))
    if not links:
        return []
    ended = meeting.status == "ended"
    frozen = {}
    if ended:
        projects = meeting.snapshot.get("projects") if isinstance(meeting.snapshot, dict) else None
        if not isinstance(projects, list):
            return []
        frozen = {str(p.get("id")): p for p in projects if isinstance(p, dict) and isinstance(p.get("report"), dict)}
    todos, fixes, events = _current_rows(links)
    today = timezone.localdate()
    rows = []
    for link in links:
        project = link.conclusion.project
        if ended:
            original = frozen.get(str(project.pk))
            if not original:
                continue
            name, text = original.get("name", ""), original["report"].get("conclusion")
        else:
            if project.deleted_at or not _on_agenda(meeting, project):
                continue
            name, text = project.name, link.conclusion.text
        if not isinstance(text, str) or not text.strip():
            continue
        row = {
            "id": link.task_id, "project_id": project.pk, "project_name": name, "conclusion": text,
            "item_kind": ITEM_KINDS[link.source], "title": "原待办已删除", "assignee": "", "assignee_name": "",
            "end_date": None, "status": "deleted", "overdue": False, "remaining_days": None,
            "jira_key": None, "event_id": None,
        }
        if link.source == "todo":
            task = todos.get(link.task_id)
            if task and task.milestone.project_id == project.pk:
                due, status = task.end_date, task.status
                row["jira_key"] = task.jira_key
            else:
                task = None
        else:
            task = fixes.get(link.task_id)
            event_id = _event_id(events, project.pk, task.remediation) if task else None
            if event_id:
                due, status = task.due_date, "done" if task.done else "open"
                job = getattr(task, "jira", None)
                row.update(event_id=event_id, item_kind=ITEM_KINDS[task.plan], jira_key=job.jira_key if job else None)
            else:
                task = None
        if task:
            assignee, name = identity(task.assignee)
            days = (due - today).days if due and status != "done" else None
            row.update(title=task.title, assignee=assignee, assignee_name=name, status=status,
                       end_date=stamp(due), overdue=days is not None and days < 0, remaining_days=days)
        rows.append(row)
    return rows


def _create(request, data, meeting, project, source):
    todo = data.get("todo")
    require(isinstance(todo, dict), "请填写待办内容")
    if source == "todo":
        mid = integer(todo.get("milestone_id"), "milestone_id")
        milestone = Milestone.objects.get(pk=mid, project=project, deleted=False)
        if "meeting_id" in todo:
            require(integer(todo["meeting_id"], "meeting_id") == meeting.pk, "待办会议与当前会议不一致")
        result, _ = write_todo(request, {**todo, "meeting_id": meeting.pk}, None, milestone)
    else:
        event_id = integer(data.get("event_id"), "event_id")
        require(todo.get("plan", source) == source, "整改计划与待办类型不一致")
        result, _ = write_task(request, {**todo, "plan": source}, project.pk, event_id)
    return result["id"]


def _check_target(data, project, source, task_id):
    if source == "todo":
        require(not project.group_id or project.group.kind != "events", "事件项目请选择整改待办")
        Todo.objects.select_for_update().get(
            pk=task_id, milestone__project=project, milestone__deleted=False, deleted=False,
        )
        return
    task = RemediationTask.objects.select_for_update().get(pk=task_id, plan=source)
    events = _event_ids([project.pk], [task.remediation])
    event_id = _event_id(events, project.pk, task.remediation)
    require(event_id and ("event_id" not in data or integer(data["event_id"], "event_id") == event_id),
            "本项目未找到该整改待办", 404)


@endpoint("POST")
@transaction.atomic
def links(request, data, pk):
    meeting = Meeting.objects.select_for_update().get(pk=pk, voided_at__isnull=True)
    project = Project.objects.select_for_update().get(pk=integer(data.get("project_id"), "project_id"))
    permit(Person.objects.filter(pk=request.user.pk, is_active=True, role=request.user.role).exists())
    permit(can_manage_project(request.user, project) or is_live_host(meeting, request.user))
    version(meeting, data)
    require(meeting.status != "ended", "会议已结束", 409)
    require(_on_agenda(meeting, project), "项目未列入本场议程")
    conclusion = Conclusion.objects.filter(meeting=meeting, project=project).first()
    require(conclusion and conclusion.text.strip(), "请先保存会议结论", 409)
    action = choice(data, "action", None, ("link", "unlink", "create"))
    kind = choice(data, "item_kind", None, tuple(ITEM_KINDS.values()))
    source = next(key for key, value in ITEM_KINDS.items() if value == kind)
    allowed = {"version", "project_id", "action", "item_kind", "todo" if action == "create" else "todo_id"}
    if source != "todo":
        allowed.add("event_id")
    require(data.keys() <= allowed, "存在不支持的关联字段")
    if action == "create":
        task_id = _create(request, data, meeting, project, source)
    else:
        task_id = integer(data.get("todo_id"), "todo_id")
        if action == "link":
            _check_target(data, project, source, task_id)
    # A task can move between short and long plans. The meeting row serializes both keys.
    sources = ("todo",) if source == "todo" else ("short", "long")
    existing = conclusion.links.filter(source__in=sources, task_id=task_id)
    context = {"project_id": project.pk, "item_kind": kind, "todo_id": task_id}
    if action == "unlink":
        require(existing.delete()[0], "未找到该执行任务关联", 404)
        audit(request.user, "conclusion_unlink", meeting, before=context)
    else:
        require(not existing.exists(), "已关联该待办，请刷新查看", 409)
        conclusion.links.create(source=source, task_id=task_id)
        audit(request.user, "conclusion_link", meeting, after=context)
    save_change(meeting)
    return meeting_detail(meeting)
