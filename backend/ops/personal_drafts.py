"""Private, editable text for project summaries and notes. Never publishes to either table."""
import re

from django.db import transaction
from django.db.models import Q
from django.views.decorators.cache import never_cache

from .http import (
    choice, date_field, endpoint, integer, permit, positive_query_int, require, save_change, text_field, version,
)
from .models import Person, Project, WritingReport
from .quarterly import allowed_projects, verify_session
from .writing import fingerprint
from .writing_sources import authorize

SCENES = ("progress", "knowledge")
DATES = ("start_date", "end_date")
META = ("id", "version", "scene", "project_id", "updated_at")


def visible(user):
    # Project notes are readable across projects. Progress follows the same membership rules as generation.
    return WritingReport.objects.filter(owner=user, status="private").filter(
        Q(scene="progress", project_id__in=allowed_projects(user).values("pk")) |
        (Q(scene="knowledge") & (Q(project_id=None) | Q(project_id__in=Project.objects.values("pk"))))
    )


def list_drafts(user, params):
    require(set(params) <= {"scene", "project_id"} and all(len(v) == 1 for k, v in params.lists()),
            "不支持的草稿查询参数")
    rows = visible(user).filter(scene=choice(params, "scene", "", SCENES))
    if "project_id" in params:
        rows = rows.filter(project_id=positive_query_int(params["project_id"], "项目"))
    fields = ("title", *DATES)
    rows = rows.order_by("-updated_at", "-pk").values(*META, *("document__" + k for k in fields))
    return [{k.removeprefix("document__"): v for k, v in row.items()} for row in rows]


def fields(user, data, *, create):
    scene = choice(data, "scene", "", SCENES)
    body = ("progress", "risk", "plans") if scene == "progress" else ("content",)
    keys = {"scene", "project_id", "title", "request_id" if create else "version", *body}
    if scene == "progress":
        keys.update(DATES)
    require(set(data) <= keys and set(body) <= set(data), "请检查草稿字段是否完整")
    pid = data.get("project_id")
    if pid is not None or scene == "progress":
        pid = integer(pid, "项目")
    authorize(user, {"scene": scene, "project_id": pid})
    doc = {"title": text_field(data, "title", limit=200)}
    start, end = (date_field(data.get(k)) for k in DATES)
    require(not (start and end and start > end), "开始日期晚于结束日期")
    doc.update(start_date=start.isoformat() if start else "", end_date=end.isoformat() if end else "")
    for key in body:
        # Validate with the usual limits while retaining the editor's indentation and line endings.
        text_field(data, key, limit=50000)
        doc[key] = data[key]
    require(any(doc[k].strip() for k in (*body, "title")), "请先填写草稿内容")
    return {"scene": scene, "scope": "project" if pid else "personal", "project_id": pid, "document": doc}


def write(request, data, pk):
    user = request.user
    deleting = data.get("action") == "delete"
    if deleting:
        require(pk and set(data) == {"action", "version"}, "请选择要删除的草稿")
    else:
        values = fields(user, data, create=pk is None)
    if pk is None:
        key = text_field(data, "request_id", limit=100, required=True)
        require(re.fullmatch("[a-zA-Z0-9._-]+", key), "请求编号格式不正确")
        digest = fingerprint(values)
    with transaction.atomic():
        if pk is None:
            # Start the repeatable-read snapshot after any simultaneous create by this owner.
            Person.objects.select_for_update().only("pk").get(pk=user.pk)
            row, _ = WritingReport.objects.get_or_create(
                owner=user, request_id="private:" + key,
                defaults={**values, "status": "private", "request_hash": digest},
            )
            require(row.status == "private" and row.request_hash == digest, "请求编号已使用，请核对草稿", 409)
        else:
            row = WritingReport.objects.select_for_update().get(owner=user, pk=pk, status="private")
            require(visible(user).filter(pk=pk).exists(), "记录不存在", 404)
            version(row, data)
            if deleting:
                # Retain only the create key so a delayed retry cannot restore deleted text.
                row.document = {}
                row.project_id = None
                row.request_hash = ""
                row.status = "deleted"
            else:
                require(row.scene == values["scene"], "不能改变草稿类型")
                row.project_id = values["project_id"]
                row.scope = values["scope"]
                row.document = values["document"]
            save_change(row)
        verify_session(request)
        if not deleting:
            permit(visible(user).filter(pk=row.pk).exists())
        return row


@never_cache
@endpoint("GET POST")
def drafts(request, data, pk=None):
    if request.method == "GET" and pk is None:
        require(not data, "不支持此查询")
        result = list_drafts(request.user, request.GET)
    else:
        require(not request.GET, "不支持此查询")
        if request.method == "POST":
            row = write(request, data, pk)
        else:
            require(not data, "不支持此查询")
            row = visible(request.user).get(pk=pk)
        result = ({"deleted": True} if row.status == "deleted" else
                  {**{k: getattr(row, k) for k in META}, **row.document})
    verify_session(request)
    if request.method == "POST" and row.status == "private":
        # Check the latest project grant outside the write transaction's snapshot.
        require(visible(request.user).filter(pk=row.pk).exists(), "记录不存在", 404)
    return result
