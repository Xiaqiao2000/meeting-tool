import re

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from .events import event_json
from .excel_output import workbook_response
from .http import endpoint
from .jira_permissions import linked_assignee
from .models import WORK_FIELDS, Milestone, Project, ProjectNote, ProjectSummary, RemediationTask
from .notes import NOTE_CATEGORY_LABELS
from .read import todos_query
from .remediation import case_of, events_query, owner_of
from .todo_excel import PRIORITIES, STATES


PROJECT_STATES = {"active": "进行中", "not_started": "未开始", "completed": "已完成", "paused": "暂缓"}
PRIORITY_LABELS = {code: label for label, code in PRIORITIES.items()}
SYNC_LABELS = {"unlinked": "未关联", "queued": "排队中", "pending": "待同步", "running": "同步中",
               "failed": "失败", "uncertain": "待确认", "synced": "已同步", "done": "已同步"}
JIRA_COLUMNS = ("Jira 工单", "Jira 状态", "Jira 经办人账号", "Jira 经办人姓名", "Jira 同步状态")


def local_time(value):
    if value:
        return timezone.localtime(value).replace(tzinfo=None, microsecond=0)


def person_label(user):
    if user:
        return f"{user.first_name}（{user.username}）" if user.first_name else user.username


def info_rows(project, is_event):
    yield from (
        ("项目ID", project.pk), ("项目名称", project.name), ("项目类型", "事件项目" if is_event else "普通项目"),
        ("所属分组", project.group.name if project.group_id else "未分组"),
        ("状态", PROJECT_STATES.get(project.status, project.status)), ("计划开始", project.start_date),
        ("计划结束", project.end_date), ("归档时间", local_time(project.archived_at)),
        ("项目风险", project.risk), ("汇报人", person_label(project.reporter)),
    )
    for user in project.followers.order_by("username").only("username", "first_name"):
        yield ("跟进人", person_label(user))
    if is_event:
        yield ("采集系统", "、".join(project.event_system_ids))


def milestone_sheets(project, milestones, historical):
    prefix = "历史" if historical else ""
    stages = milestones.select_related("assignee").order_by("order", "pk")
    stage_rows = (
        (s.pk, s.title, s.description, person_label(s.assignee), s.start_date, s.end_date, s.order)
        for s in stages.iterator()
    )
    todos = todos_query().filter(milestone__project=project, milestone__deleted=False).order_by("milestone__order", "milestone_id", "pk")
    todo_rows = (
        (t.milestone_id, t.milestone.title, t.pk, t.title, t.description, person_label(t.assignee),
         STATES.get(t.status, t.status), PRIORITY_LABELS.get(t.priority, t.priority),
         t.start_date, t.end_date, t.block_reason, local_time(t.created_at), local_time(t.completed_at),
         t.jira_key, t.jira_status, linked_assignee(t), t.jira_assignee_name, SYNC_LABELS.get(t.sync_state, t.sync_state),
         *((t.work_notes or {}).get(k, "") for k in WORK_FIELDS))
        for t in todos.iterator()
    )
    return [
        (prefix + "里程碑", ("里程碑ID", "里程碑", "说明", "负责人", "开始日期", "截止日期", "排序"), stage_rows),
        (prefix + "待办", ("里程碑ID", "里程碑", "待办ID", "待办标题", "说明", "跟进人", "状态", "优先级",
                          "开始日期", "截止日期", "阻塞原因", "创建时间", "完成时间", *JIRA_COLUMNS,
                          "工作进展", "完成成果", "实际效果", "后续事项"), todo_rows),
    ]


def event_rows(project):
    rows = project.events.select_related("incident", "recorder").order_by("occurred_at", "pk")
    for event in rows.iterator():
        item = event_json(event)
        yield (event.pk, item["jira_key"], event.title, event.description, local_time(event.occurred_at) or "待补录",
               "自动采集" if event.incident_id else "手工登记", "、".join(item["system_ids"]),
               item["level"], item["event_reason_type"], item["affected_service"], item["handle_process"],
               item["recorder_name"], event.detail_url, local_time(event.updated_at), item["system"])


def plan_rows(events):
    for event in events.iterator():
        case = case_of(event)
        key = event.incident.jira_key if event.incident_id else ""
        yield (event.pk, key, event.title, person_label(owner_of(event, case)),
               case.short_plan if case else "", case.long_plan if case else "")


def remediation_task_rows(events):
    tasks = RemediationTask.objects.select_related("assignee", "jira").order_by("pk")
    scoped = events.prefetch_related(
        Prefetch("incident__remediation__tasks", queryset=tasks),
        Prefetch("private_remediation__tasks", queryset=tasks),
    )
    for event in scoped.iterator(chunk_size=250):
        case = case_of(event)
        if not case:
            continue
        key = event.incident.jira_key if event.incident_id else ""
        for task in case.tasks.all():
            job = getattr(task, "jira", None)
            jira_values = (job.jira_key, job.jira_status, job.jira_assignee_account, job.jira_assignee_name,
                           SYNC_LABELS.get(job.state, job.state)) if job else (None, None, None, None, "未关联")
            yield (event.pk, key, event.title, "短期" if task.plan == "short" else "长期",
                   task.pk, task.title, person_label(task.assignee), "已完成" if task.done else "未完成",
                   PRIORITY_LABELS.get(task.priority, task.priority), task.due_date, task.block_reason, *jira_values,
                   job.payload.get("start_date") if job else None, job.payload.get("end_date") if job else None)


def event_sheets(project):
    events = events_query().filter(project=project).select_related("project__reporter").order_by("occurred_at", "pk")
    link_columns = ("项目事件ID", "事件编号", "事件名称")
    return [
        ("事件", (*link_columns, "事件描述", "故障发生时间", "来源", "采集系统ID", "级别", "事件原因类型", "业务影响",
                 "处置过程", "记录人", "详情链接", "更新时间", "事件系统"), event_rows(project)),
        ("整改方案", (*link_columns, "整改负责人", "短期方案", "长期方案"), plan_rows(events)),
        ("整改待办", (*link_columns, "所属方案", "待办ID", "待办标题", "跟进人", "状态", "优先级", "截止日期",
                     "阻塞原因", *JIRA_COLUMNS, "Jira 开始日期", "Jira 截止日期"), remediation_task_rows(events)),
    ]


def note_rows(project):
    rows = (
        ProjectNote.objects.filter(project=project, deleted_at__isnull=True)
        .select_related("author")
        .order_by("-pinned", "-updated_at", "-pk")
    )
    for note in rows.iterator():
        yield (
            "是" if note.pinned else "否",
            NOTE_CATEGORY_LABELS.get(note.category, note.category),
            note.title,
            note.content,
            person_label(note.author),
            local_time(note.updated_at),
        )


@endpoint("GET")
@transaction.atomic
def export_project(request, data, project_id):
    project = Project.objects.select_related("group", "reporter").get(pk=project_id)
    is_event = project.group_id is not None and project.group.kind == "events"
    sheets = event_sheets(project) if is_event else []
    milestones = Milestone.objects.filter(project=project, deleted=False)
    if not is_event or milestones.exists():
        sheets.extend(milestone_sheets(project, milestones, historical=is_event))
    summaries = ProjectSummary.objects.filter(project=project).order_by("-end_date", "-pk")
    sheets.append(("项目总结", ("开始日期", "结束日期", "项目进展", "风险", "后续计划"),
                   summaries.values_list("start_date", "end_date", "progress", "risk", "plans").iterator()))
    sheets.append(("项目经验", ("置顶", "分类", "标题", "正文", "作者", "更新时间"), note_rows(project)))
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", project.name).strip(" .")
    filename = f"项目导出-{project.pk}-{safe_name}.xlsx" if safe_name else f"项目导出-{project.pk}.xlsx"
    return workbook_response("项目信息", ("字段", "内容"), info_rows(project, is_event), extra_sheets=sheets, filename=filename)
