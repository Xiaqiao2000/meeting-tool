import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.http import HttpResponse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import content_disposition_header

from .accounts import authorize_person_change, set_person_fields
from .http import Problem, audit, endpoint, manager, permit, require
from .models import Person
from .people_excel import parse_workbook
from .read import person_json


@endpoint("GET")
def template(request, data):
    permit(manager(request.user))
    path = Path(__file__).with_name("templates") / "人员导入模板.xlsx"
    return HttpResponse(
        path.read_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": content_disposition_header(True, path.name)},
    )


@endpoint("POST", json_body=False)
def import_excel(request, data):
    permit(manager(request.user))
    mode = request.GET.get("mode")
    require(mode in ("preview", "commit"), "请选择预览或确认导入")
    files = request.FILES.getlist("file")
    require(len(files) == 1, "请选择一个 .xlsx 文件")
    try:
        rows = parse_workbook(files[0])
    except ValueError as exc:
        raise Problem(str(exc)) from exc
    try:
        with transaction.atomic():
            return process_rows(request.user, rows, mode, request.POST.get("preview_key", ""))
    except (IntegrityError, OperationalError) as exc:
        if getattr(exc.__cause__, "errno", None) in (1062, 1205, 1213):
            raise Problem("人员正在被其他操作更新，请重新预览后确认导入", 409) from exc
        raise


def process_rows(actor, rows, mode, preview_key):
    people = Person.objects.filter(username__in=[r["id"] for r in rows if not r["error"]])
    if mode == "commit":
        people = people.select_for_update().order_by("pk")
    existing = {p.username.casefold(): p for p in people}
    changes = []
    snapshot = []
    summary = {"rows": rows, "created": 0, "updated": 0, "errors": 0}
    for row in rows:
        person = existing.get(row["id"].casefold())
        row["action"] = "update" if person else "create"
        if not row["error"]:
            before = person_json(person, include_mobile=True) if person else None
            if person is None:
                person = Person(username=row["id"])
                person.set_unusable_password()
            try:
                fields = {key: row[key] for key in ("name", "role", "dept", "email", "mobile") if row[key]}
                authorize_person_change(actor, person, fields, importing=True)
                set_person_fields(person, fields)
            except (Problem, ValidationError) as exc:
                row["error"] = "，".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            else:
                after = person_json(person, include_mobile=True)
                snapshot.append((person.pk, before, after))
                changes.append((person, before, after))
                summary["updated" if before else "created"] += 1
                for key in ("role", "dept", "email", "mobile"):
                    row[key] = after[key]
        if row["error"]:
            summary["errors"] += 1

    if summary["errors"]:
        if mode == "commit":
            return {**summary, "error": "请修正表格中标注的行后重新上传"}, 422
        return summary

    payload = json.dumps([actor.pk, snapshot], ensure_ascii=False, separators=(",", ":"))
    signature = salted_hmac("people-excel-preview", payload, algorithm="sha256").hexdigest()
    if mode == "preview":
        return {**summary, "preview_key": signature}
    require(constant_time_compare(preview_key, signature), "人员信息已变化，请重新预览后确认导入", 409)
    for person, before, after in changes:
        if before != after:
            person.save()
            audit(actor, "import", person, before=before, after=after)
    return {**summary, "count": len(changes)}
