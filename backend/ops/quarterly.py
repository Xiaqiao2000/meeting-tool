"""Session-scoped quarterly drafts, immutable editions, evidence and Word downloads."""

import re
from io import BytesIO

from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from .http import (
    choice, endpoint, permit, positive_query_int, require, text_field, version,
)
from .models import Person, Project, QuarterlyEdition, QuarterlySummary
from .quarterly_data import Period, render_quarter
from .summaries import can_write_summary


SECTION_KEYS = ("overview", "results", "risks", "plans")


def allowed_projects(user):
    projects = Project.objects.select_related("group")
    if user.effective_role != "admin":
        projects = projects.filter(Q(reporter_id=user.pk) | Q(followers=user)).distinct()
    return projects


def verify_session(request):
    user = request.user
    active = Session.objects.filter(session_key=request.session.session_key, expire_date__gt=timezone.now())
    require(active.exists(), "请先登录", 401)
    permit(Person.objects.filter(pk=user.pk, username=user.username, role=user.role, is_active=True).exists())


@never_cache
@endpoint("GET")
def projects(request, data):
    require(not request.GET and not data, "不支持指定其他账号")
    options = [{
        "id": project.pk, "name": project.name, "status": project.status,
        "group_kind": project.group.kind if project.group_id else "standard",
        "can_write": can_write_summary(request.user, project, involved=True),
    } for project in allowed_projects(request.user).order_by("name", "pk")]
    verify_session(request)
    return options


@never_cache
@endpoint("GET")
def current_access(request, data):
    """Let an open tab discard stale content without reading a report or its history."""
    require(not data and set(request.GET) <= {"project_id"}, "不支持的查询参数")
    writable = True
    if "project_id" in request.GET:
        require(len(request.GET.getlist("project_id")) == 1, "请指定单个项目")
        pid = positive_query_int(request.GET["project_id"], "project_id")
        project = allowed_projects(request.user).filter(pk=pid).first()
        permit(project is not None)
        writable = can_write_summary(request.user, project, involved=True)
    verify_session(request)
    return {"viewer": request.user.username, "can_write": writable}


def access(request, scope, year, quarter, operation):
    write = request.method == "POST"
    require(scope in ("personal", "project"), "记录不存在", 404)
    require(operation in ("summary", "export", "evidence"), "记录不存在", 404)
    require(not write or operation == "summary", "请求方法不支持", 405)
    keys = {"project_id"} if scope == "project" else set()
    if not write:
        keys.add("edition")
        if operation == "evidence":
            keys.update(["filter", "page", "page_size"])
    require(set(request.GET) <= keys and all(len(v) == 1 for _, v in request.GET.lists()), "不支持的查询参数")
    period = Period(year, quarter)
    project = None
    if scope == "project":
        pid = positive_query_int(request.GET.get("project_id"), "project_id")
        projects = Project.objects.select_related("group")
        if write:
            projects = projects.select_for_update()
        project = projects.get(pk=pid)
    users = Person.objects.filter(pk=request.user.pk, is_active=True)
    actor = (users.select_for_update() if write else users).first()
    permit(actor and actor.effective_role in ("admin", "sre", "member"))
    if project:
        permit(actor.effective_role == "admin" or project.involves(actor))
    can_write = not project or can_write_summary(actor, project, involved=True)
    permit(not write or can_write)
    lookup = dict(owner_id=None if project else actor.pk, project=project, year=year, quarter=quarter)
    summaries = QuarterlySummary.objects.filter(**lookup)
    row = (summaries.select_for_update() if write else summaries).first()
    if row is None:
        row = QuarterlySummary(**lookup, version=0)
    return actor, project, period, row, can_write


def update_draft(row, data, period):
    version(row, data)
    action = choice(data, "action", "", ("save", "finalize", "generate", "revise"))
    fields = {"save": {"changes", "layout"}, "generate": {"style", "reset_keys"}}
    require(set(data) <= {"action", "version"} | fields.get(action, set()), "包含不支持的字段")
    require(row.final == (action == "revise"), "定稿状态已变更，请重新核对", 409)
    if action == "save":
        changes = data.get("changes")
        require(isinstance(changes, dict) and changes and changes.keys() <= set(SECTION_KEYS), "请提交改动的段落")
        for key in changes:
            row.changes[key] = text_field(changes, key, limit=50000, required=True)
        if "layout" in data:
            layout = data.get("layout")
            require(layout in ("", None, "projects"), "不支持的总结布局")
            if layout == "projects":
                row.changes["_layout"] = "projects"
            else:
                row.changes.pop("_layout", None)
    elif action == "generate":
        row.style = choice(data, "style", row.style, ("compact", "detail"))
        reset = data.get("reset_keys", [])
        require(isinstance(reset, list) and all(key in SECTION_KEYS for key in reset), "请选择有效的段落")
        for key in reset:
            row.changes.pop(key, None)
        if not any(k in row.changes for k in SECTION_KEYS):
            row.changes.pop("_layout", None)
    elif action == "finalize":
        require(period.ended, "季度结束后才能定稿", 409)
        row.final = True
        row.edition += 1
    else:
        row.final = False
    row.version += 1
    row.save()


def evidence_page(params, document, rows):
    key = params.get("filter", "all")
    valid = {"all", "open", "notes", *(metric["key"] for metric in document["metrics"])}
    for section in document["sections"]:
        valid.update(topic["key"] for topic in section.get("topics", []))
    require(key in valid, "请选择有效的统计项")
    page = positive_query_int(params.get("page", "1"), "page")
    size = positive_query_int(params.get("page_size", "5"), "page_size")
    require(size <= 50, "每页最多显示 50 条")
    selected = [row for row in rows if key in row["filters"]]
    start = (page - 1) * size
    items = [{k: v for k, v in row.items() if k != "filters"} for row in selected[start:start + size]]
    return {"items": items, "total": len(selected), "page": page, "page_size": size}


CN_NUMS = "一二三四五六七八九十"
BREAKDOWN_BASE_COLUMNS = (
    ("name", "项目"),
    ("carry", "结转"),
    ("created", "新增"),
    ("involved", "涉及"),
    ("completed", "完成"),
    ("open", "未完"),
    ("late", "逾期"),
    ("blocked", "阻塞"),
    ("fixes", "整改"),
    ("future", "排期"),
)
PROGRESS_LINE_RE = re.compile(r"^(?:整体|会议范围|筛选)完成度\s")
CONTRIBUTION_LINE_RE = re.compile(r"^(本人(?:贡献|安排))[：:　](.+)$")
ORDERED_LINE_RE = re.compile(r"^\d+[.、]\s+.+")


def breakdown_columns(rows):
    cols = list(BREAKDOWN_BASE_COLUMNS)
    if any((row.get("reopened") or 0) > 0 for row in rows):
        cols.append(("reopened", "重开"))
    if any((row.get("unverified") or 0) > 0 for row in rows):
        cols.append(("unverified", "待核"))
    return cols


def word_section(doc, text):
    for line in text.replace("\r\n", "\n").split("\n"):
        value = line.strip()
        if not value:
            continue
        if re.fullmatch(r"【[^【】]+】", value):
            doc.add_heading(value[1:-1], level=2)
        elif re.fullmatch(r"「[^「」]+」", value):
            doc.add_heading(value[1:-1], level=3)
        elif value.startswith("- "):
            p = doc.add_paragraph(value[2:].lstrip(), style="List Bullet")
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
        elif PROGRESS_LINE_RE.match(value):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(3)
            run = p.add_run(value)
            run.bold = True
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor.from_string("475569")
        elif m := CONTRIBUTION_LINE_RE.match(value):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(4)
            head = p.add_run(m.group(1) + "：")
            head.bold = True
            head.font.color.rgb = RGBColor.from_string("334155")
            p.add_run(m.group(2).strip())
        elif ORDERED_LINE_RE.match(value):
            p = doc.add_paragraph(value)
            p.paragraph_format.left_indent = Mm(4)
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
        else:
            p = doc.add_paragraph(value)
            p.paragraph_format.space_after = Pt(4)


def word_body(doc, data):
    sections = [s for s in data["sections"] if not data.get("layout") or s["text"].strip() != "暂无可核实记录。"]
    for index, section in enumerate(sections):
        prefix = f"{CN_NUMS[index]}、" if index < len(CN_NUMS) else f"{index + 1}、"
        doc.add_heading(f"{prefix}{section['label']}", level=1)
        word_section(doc, section["text"])


def export_word(data):
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(25)
    for name, size in (("Normal", 11), ("Title", 18), ("Heading 1", 13), ("Heading 2", 12),
                       ("Heading 3", 11), ("List Bullet", 11)):
        style = doc.styles[name]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("243852")
        # The built-in Word themes otherwise choose different CJK fonts by locale.
        fonts = style.element.get_or_add_rPr().rFonts
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme"):
            fonts.attrib.pop(qn("w:" + attr), None)
        fonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        if name == "Title" or name.startswith("Heading"):
            style.font.bold = True
            style.paragraph_format.keep_with_next = True
            style.paragraph_format.space_before = Pt(
                12 if name == "Heading 1" else 10 if name == "Heading 2" else 6 if name == "Heading 3" else 0
            )
            style.paragraph_format.space_after = Pt(5 if name in ("Title", "Heading 1") else 3)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.45
    quarter = "" if "scene" in data else f"{data['year']} 年第{'一二三四'[data['quarter'] - 1]}季度"
    title = doc.add_heading(f"{quarter} {data['title']}".strip(), level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    state = "修订草稿" if data["edition"] else "草稿"
    if data["status"] == "final":
        state = "定稿" if "scene" in data else f"定稿 V{data['edition']}"
    cutoff = "" if data["ended"] else "（截至当前）"
    period = doc.add_paragraph(f"{data['start_date']} 至 {data['as_of']}{cutoff} · {state}")
    period.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if data.get("layout") == "projects":
        word_body(doc, data)
    if data.get("project_rows"):
        if data.get("layout") == "projects":
            doc.add_heading("附表：本期本人任务统计" if data["scope"] == "personal" else "附表：本期项目统计", level=1)
        cols = breakdown_columns(data["project_rows"])
        fields = tuple(key for key, _ in cols)
        labels = tuple(label for _, label in cols)
        table = doc.add_table(rows=1, cols=len(cols))
        table.style = "Table Grid"
        table.autofit = False
        num_cols = len(cols) - 1
        num_width = max(10, min(13, 120 // max(1, num_cols)))
        name_width = 160 - num_width * num_cols
        for column, width in zip(table.columns, (name_width, *([num_width] * num_cols))):
            column.width = Mm(width)
        for cell, name in zip(table.rows[0].cells, labels):
            cell.text = name
        for row in data["project_rows"]:
            for cell, field in zip(table.add_row().cells, fields):
                cell.text = str(row.get(field, 0))
        for index, row in enumerate(table.rows):
            for col, cell in enumerate(row.cells):
                cell.width = table.columns[col].width
                paragraph = cell.paragraphs[0]
                paragraph.paragraph_format.space_after = Pt(2)
                paragraph.paragraph_format.space_before = Pt(2)
                if col:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in paragraph.runs:
                    run.font.size = Pt(9)
                    run.bold = index == 0
    if not data.get("layout"):
        word_body(doc, data)
    if data.get("suggestions"):
        doc.add_heading("建议（待确认）", level=1)
        for advice in data["suggestions"]:
            doc.add_paragraph(advice, style="List Bullet")
    for warning in data["warnings"]:
        doc.add_paragraph("统计说明：" + warning)
    stream = BytesIO()
    doc.save(stream)
    filename = f"工作总结-{data['start_date']}-{state}.docx" if "scene" in data else f"quarterly-{data['scope']}-{data['year']}-Q{data['quarter']}-{state}.docx"
    return HttpResponse(stream.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": content_disposition_header(True, filename)})


@never_cache
@endpoint("GET POST")
def quarterly(request, data, scope, year, quarter, operation="summary"):
    response = build_response(request, data, scope, year, quarter, operation)

    if operation == "export":
        response = export_word(response)
    # The read snapshot is REPEATABLE READ. Leave it before checking whether a
    # long-running report or download outlived the session or project grant.
    if request.method == "GET":
        verify_session(request)
        if scope == "project":
            current = allowed_projects(request.user).filter(pk=request.GET["project_id"]).first()
            permit(current is not None)
            if operation == "summary" and response["can_write"]:
                response["can_write"] = can_write_summary(request.user, current, involved=True)
    return response


@transaction.atomic
def build_response(request, data, scope, year, quarter, operation):
    actor, project, period, row, can_write = access(request, scope, year, quarter, operation)
    write = request.method == "POST"
    if write:
        update_draft(row, data, period)
    else:
        require(not data, "不支持指定其他账号")
    requested = positive_query_int(request.GET["edition"], "edition") if "edition" in request.GET else None
    if requested or (row.final and not write):
        require(row.pk is not None, "未找到该定稿版本", 404)
        saved = row.editions.get(edition=requested or row.edition)
        document, evidence = saved.document, saved.evidence
    else:
        document, evidence = render_quarter(row, period, project)
        if row.final:
            QuarterlyEdition.objects.create(summary=row, edition=row.edition, document=document, evidence=evidence,
                                            editor=actor)
    if operation == "evidence":
        return evidence_page(request.GET, document, evidence)
    document = {
        **document, "status": "final" if requested or row.final else "draft", "version": row.version,
        "edition": requested or row.edition, "can_write": can_write and not requested,
    }
    if operation == "export":
        return document
    document["history"] = [{
        "edition": saved.edition, "at": saved.at.isoformat(),
        "editor": saved.editor.first_name or saved.editor.username,
    } for saved in row.editions.select_related("editor").defer("document", "evidence").order_by("-edition")] if row.pk else []
    return document
