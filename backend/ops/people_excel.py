"""Read the personnel import sheet without evaluating formulas or following links."""

from collections import Counter
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.ElementTree import iterparse
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from openpyxl import load_workbook

from .directory import ACCOUNT_PATTERN

SHEET = "人员导入"
COLUMNS = {"账号": "id", "姓名": "name", "角色": "role", "部门": "dept", "邮箱": "email", "手机号": "mobile"}
LIMITS = {"id": 128, "name": 150, "dept": 30, "email": 64, "mobile": 16}
ROLES = {
    "sre": "sre", "系统sre": "sre", "系统 sre": "sre",
    "member": "member", "业务成员": "member", "成员": "member",
    "普通成员": "member",
}
MAX_BYTES = 2 * 1024 * 1024
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


class WorkbookError(ValueError):
    """A workbook-wide error safe to display to the importer."""


def _check_package(stream):
    # read_only worksheets are lazy, but shared strings and styles load eagerly.
    # Bound the whole package before handing any part to openpyxl.
    with ZipFile(stream) as archive:
        parts = archive.infolist()
        if len(parts) > 128 or sum(p.file_size for p in parts) > 8 * 1024 * 1024:
            raise WorkbookError("工作簿解压后过大或包含过多组件，请使用人员导入模板")
        if len({p.filename for p in parts}) != len(parts):
            raise WorkbookError("工作簿包含重复组件，请重新保存为 .xlsx")
        elements = 0
        is_xlsx = False
        for part in parts:
            if part.flag_bits & 1 or part.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                raise WorkbookError("请使用未加密的标准 .xlsx 文件")
            if not part.filename.lower().endswith((".xml", ".rels")):
                continue
            with archive.open(part) as xml:
                depth = 0
                for event, node in iterparse(xml, events=("start", "end"), forbid_dtd=True):
                    if event == "end":
                        node.clear()
                        depth -= 1
                        continue
                    depth += 1
                    elements += 1
                    if depth > 64 or elements > 100_000:
                        raise WorkbookError("工作簿结构过于复杂，请使用人员导入模板")
                    if part.filename == "[Content_Types].xml" and node.get("ContentType") == XLSX_TYPE:
                        is_xlsx = True
        if not is_xlsx:
            raise WorkbookError("请上传标准 Excel 工作簿（.xlsx）")


def _blank(cell):
    return cell.value is None or isinstance(cell.value, str) and not cell.value.strip()


def _headers(cells):
    positions = {}
    for index, cell in enumerate(cells):
        if _blank(cell):
            continue
        name = cell.value.strip() if isinstance(cell.value, str) else ""
        if cell.data_type == "f" or name not in COLUMNS:
            raise WorkbookError(f"「{SHEET}」第 1 行第 {index + 1} 列表头无效，请使用模板表头")
        if name in positions.values():
            raise WorkbookError(f"「{SHEET}」第 1 行表头「{name}」重复")
        positions[index] = name
    if not {"账号", "姓名"}.issubset(positions.values()):
        raise WorkbookError(f"请在「{SHEET}」第 1 行填写表头，必须包含「账号」和「姓名」")
    return positions


def _person(number, cells, positions):
    row = dict.fromkeys(COLUMNS.values(), "")
    errors = []
    for index, cell in enumerate(cells):
        if _blank(cell):
            continue
        label = positions.get(index)
        if cell.data_type == "f":
            errors.append(f"{label or f'第 {index + 1} 列'}不能使用公式")
            continue
        if label is None:
            errors.append(f"第 {index + 1} 列有内容但没有表头")
            continue
        field = COLUMNS[label]
        # Excel often autoformats domestic phone numbers as integers. Values with a
        # leading zero or country prefix should be entered in the template's text column.
        value = str(cell.value) if field == "mobile" and type(cell.value) is int else cell.value
        if cell.data_type == "e" or not isinstance(value, str):
            errors.append(f"{label}须填写文本，请检查单元格类型")
            continue
        value = value.strip()
        row[field] = value
        if field in LIMITS and len(value) > LIMITS[field]:
            errors.append(f"{label}不能超过 {LIMITS[field]} 个字符")
        elif any(ord(char) < 32 for char in value):
            errors.append(f"{label}含有无效字符")
    if not row["id"] or not row["name"]:
        errors.append("账号和姓名必填")
    if row["id"] and not ACCOUNT_PATTERN.fullmatch(row["id"]):
        errors.append("域账号格式错误")
    if row["role"]:
        role = ROLES.get(row["role"].lower())
        if role:
            row["role"] = role
        else:
            errors.append("角色无效，请填写 SRE 或普通成员")
    if row["email"]:
        try:
            validate_email(row["email"])
        except ValidationError:
            errors.append("邮箱格式无效")
    return {"row": number, **row, "error": "；".join(errors)}


def _read_sheet(sheet):
    # Ignore stale Excel dimensions. Limit the actual rows/columns traversed,
    # including sparse input, without truncating later applicants silently.
    sheet.reset_dimensions()
    rows = sheet.iter_rows()
    first = next(rows, ())
    if len(first) > 64:
        raise WorkbookError(f"「{SHEET}」列数过多，请使用模板")
    positions = _headers(first)
    people = []
    for number, cells in enumerate(rows, 2):
        if number > 10_001 or len(cells) > 64:
            raise WorkbookError(f"「{SHEET}」使用区域过大，请移除多余空行和空列")
        if all(_blank(cell) for cell in cells):
            continue
        if len(people) == 1000:
            raise WorkbookError("每次最多导入 1000 条人员记录")
        people.append(_person(number, cells, positions))
    if not people:
        raise WorkbookError(f"没有待导入的人员，请在「{SHEET}」工作表从第 2 行开始填写")
    counts = Counter(p["id"].casefold() for p in people if p["id"])
    for p in people:
        if p["id"] and counts[p["id"].casefold()] > 1:
            p["error"] = "；".join(filter(None, [p["error"], "工作表内账号重复（忽略大小写）"]))
    return people


def parse_workbook(upload, sheet_name=SHEET, read_sheet=_read_sheet):
    """Return row-numbered people and validation errors, or raise ValueError."""
    if getattr(upload, "name", "") and not str(upload.name).lower().endswith(".xlsx"):
        raise WorkbookError("请上传 .xlsx 格式的 Excel 文件")
    try:
        upload.seek(0)
        payload = upload.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise WorkbookError("Excel 文件不能超过 2 MiB")
        stream = BytesIO(payload)
        _check_package(stream)
        workbook = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        try:
            if sheet_name not in workbook.sheetnames:
                raise WorkbookError(f"缺少「{sheet_name}」工作表，请使用对应导入模板")
            return read_sheet(workbook[sheet_name])
        finally:
            workbook.close()
    except WorkbookError:
        raise
    except Exception:
        # ZIP, XML and Excel readers signal malformed uploads with different
        # exceptions. Never expose file contents or parser internals to users.
        raise ValueError("无法读取 Excel 工作簿，请使用未损坏的标准 .xlsx 模板") from None
