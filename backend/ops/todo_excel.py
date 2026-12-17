from datetime import date, datetime
from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.db import transaction
from django.db.models import Q

from .excel_output import workbook_response
from .http import Problem, endpoint, positive_query_int, require
from .models import WORK_FIELDS, Milestone, TodoImportReceipt
from .people_excel import WorkbookError, parse_workbook
from .projects import check_meeting, filter_todos, is_live_host, write_todo
from .read import todos_query

SHEET = "待办导入"
COLUMNS = {
    "里程碑ID": "milestone_id",
    "待办标题": "title",
    "跟进人账号": "assignee",
    "优先级": "priority",
    "开始日期": "start_date",
    "截止日期": "end_date",
    "说明": "description",
    "阻塞原因": "block_reason",
}
PRIORITIES = {"紧急": "urgent", "高": "high", "中": "medium", "低": "low"}
STATES = {"open": "未开始", "doing": "进行中", "done": "已完成"}


def import_scope(params):
    scope = {key: positive_query_int(params[key], key) for key in ("project_id", "meeting_id") if key in params}
    require("meeting_id" not in scope or "project_id" in scope, "会议导入须指定项目")
    return scope


@endpoint("GET")
@transaction.atomic
def template(request, data):
    scope = import_scope(request.GET)
    project_id = scope.get("project_id")
    milestones = Milestone.objects.select_related("project").filter(
        deleted=False, project__deleted_at__isnull=True
    ).exclude(project__group__kind="events")
    if project_id:
        milestones = milestones.filter(project_id=project_id)
    if request.user.effective_role != "admin" and not is_live_host(check_meeting(scope, project_id), request.user):
        involved = Q(project__followers=request.user)
        if request.user.effective_role == "sre":
            involved |= Q(project__reporter=request.user)
        milestones = milestones.filter(involved).distinct()
    references = milestones.order_by("project_id", "order", "pk").values_list(
        "project__name", "title", "pk"
    )
    return workbook_response(
        SHEET,
        list(COLUMNS),
        [],
        extra_sheets=[("里程碑参考", ["项目", "里程碑", "里程碑ID"], references)],
    )


def parse_sheet(sheet):
    sheet.reset_dimensions()
    rows = sheet.iter_rows()
    headers = [c.value for c in next(rows, ())]
    if (
        len(headers) != len(set(headers))
        or any(h not in COLUMNS for h in headers)
        or not set(list(COLUMNS)[:3]) <= set(headers)
    ):
        raise WorkbookError("请使用待办导入模板，前三个必填字段缺一不可")
    result = []
    for index, cells in enumerate(rows, 2):
        if index > 10001 or len(cells) > 64:
            raise WorkbookError("工作表使用区域过大")
        if all(c.value is None for c in cells):
            continue
        if len(result) >= 1000:
            raise WorkbookError("每次最多导入 1000 条待办")
        values, errors = {}, []
        for i, cell in enumerate(cells):
            if cell.value is None:
                continue
            if i >= len(headers) or cell.data_type in ("f", "e"):
                errors.append("存在无表头数据、公式或错误值")
                continue
            key, value = COLUMNS[headers[i]], cell.value
            if isinstance(value, datetime):
                value = value.date()
            if isinstance(value, date):
                value = value.isoformat()
            if key == "milestone_id":
                if (
                    str(value).isascii()
                    and str(value).isdecimal()
                    and len(str(value)) <= 18
                ):
                    values[key] = int(value)
                else:
                    errors.append("里程碑ID须为整数")
            elif not isinstance(value, str):
                errors.append(headers[i] + "格式有误")
            else:
                values[key] = value.strip()
        if values.get("priority"):
            values["priority"] = PRIORITIES.get(values["priority"], values["priority"])
        result.append((index, values, errors))
    if not result:
        raise WorkbookError("没有待导入的待办")
    return result


@endpoint("POST", json_body=False)
@transaction.atomic
def import_excel(request, data):
    mode = request.GET.get("mode")
    require(mode in ("preview", "commit"), "请选择预览或确认导入")
    scope = import_scope(request.GET)
    files = request.FILES.getlist("file")
    require(len(files) == 1, "请选择一个 .xlsx 文件")
    upload = files[0]
    try:
        parsed = parse_workbook(upload, SHEET, parse_sheet)
    except ValueError as exc:
        raise Problem(str(exc)) from exc
    upload.seek(0)
    fingerprint = sha256(upload.read()).hexdigest()
    token = request.POST.get("preview_key", "")
    receipt = None
    if mode == "commit":
        try:
            claim = signing.loads(token, salt="todo-import", max_age=3600)
        except signing.BadSignature:
            raise Problem("请重新预览待办导入", 409) from None
        require(
            claim[:2] == [request.user.pk, fingerprint] and (claim[3] if len(claim) > 3 else {}) == scope,
            "工作簿、登录人员或导入范围已变化，请重新预览",
            409,
        )
        receipt, new = TodoImportReceipt.objects.get_or_create(
            token=claim[2], defaults={"actor": request.user, "created": 0}
        )
        if not new:
            return {
                "rows": [],
                "valid": True,
                "preview_key": token,
                "created": receipt.created,
            }
    rows = []
    valid_rows = []
    milestones = Milestone.objects.select_related("project").filter(deleted=False, project__deleted_at__isnull=True)
    if "project_id" in scope:
        milestones = milestones.filter(project_id=scope["project_id"])
    for index, values, errors in parsed:
        milestone = milestones.filter(pk=values.get("milestone_id")).first()
        if not milestone:
            errors.append("请使用当前项目的有效里程碑 ID" if scope else "里程碑不存在，请核对参考表")
        if "meeting_id" in scope:
            values["meeting_id"] = scope["meeting_id"]
        if not errors:
            try:
                write_todo(request, values, None, milestone, validate_only=True)
            except Problem as exc:
                errors.append(str(exc))
        rows.append({
            "row": index,
            "title": values.get("title", ""),
            "project_name": milestone.project.name if milestone else "",
            "milestone_title": milestone.title if milestone else "",
            "assignee": values.get("assignee", ""),
            "priority": values.get("priority", "medium"),
            "start_date": values.get("start_date"),
            "end_date": values.get("end_date"),
            "errors": errors,
        })
        if not errors:
            valid_rows.append((values, milestone))
    valid = len(valid_rows) == len(rows)
    result = {"rows": rows, "valid": valid, "created": 0, "preview_key": ""}
    if mode == "preview":
        if valid:
            result["preview_key"] = signing.dumps(
                [request.user.pk, fingerprint, str(uuid4()), scope], salt="todo-import"
            )
        return result
    if not valid:
        transaction.set_rollback(True)
        return {**result, "error": "请更正标记行后重新导入"}, 422
    for values, milestone in valid_rows:
        write_todo(request, values, None, milestone)
    receipt.created = result["created"] = len(rows)
    receipt.save(update_fields=["created"])
    return result


@endpoint("GET")
def export(request, data):
    qs = filter_todos(todos_query(), request.user, request.GET).select_related(
        "milestone__project"
    )
    if (request.GET.get("include_done") != "1" and request.GET.get("status") != "done"
            and request.GET.get("date_by") != "completed"):
        qs = qs.exclude(status="done")
    labels = {v: k for k, v in PRIORITIES.items()}
    rows = (
        (
            t.milestone.project.name,
            t.milestone.title,
            t.milestone_id,
            t.title,
            t.assignee.username,
            STATES.get(t.status, t.status),
            labels.get(t.priority, t.priority),
            t.start_date,
            t.end_date,
            t.description,
            t.block_reason,
            t.jira_key,
            *((t.work_notes or {}).get(key, "") for key in WORK_FIELDS),
        )
        for t in qs.order_by("id").iterator(chunk_size=500)
    )
    return workbook_response(
        "待办清单",
        [
            "项目",
            "里程碑",
            "里程碑ID",
            "待办标题",
            "跟进人账号",
            "状态",
            "优先级",
            "开始日期",
            "截止日期",
            "说明",
            "阻塞原因",
            "Jira工单",
            "工作进展",
            "完成成果",
            "实际效果",
            "后续事项",
        ],
        rows,
    )
