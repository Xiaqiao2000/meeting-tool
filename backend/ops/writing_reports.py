"""Private work reports with deduplicated creates and immutable finalized editions."""
from copy import deepcopy
import hmac
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .http import choice, endpoint, manager, permit, require, save_change, text_field, version
from .models import QuarterlySummary, WritingReport
from .quarterly import SECTION_KEYS, allowed_projects, export_word, verify_session
from .writing import fingerprint, seal, source_fingerprint
from .writing_sources import authorize, material, options


def visible(user):
    rows = WritingReport.objects.filter(owner=user, status__in=("draft", "final"))
    if not manager(user):
        rows = rows.exclude(scope="team")
    return rows.filter(Q(project=None) | Q(project_id__in=allowed_projects(user).values("pk")))


def summary_options(doc):
    return options({k: doc[k] for k in ("scene", "scope", "period", "start_date", "end_date", "style", "project_id", "layout")
                    if k in doc and doc[k] is not None})


def scope_identity(opt):
    return tuple(opt.get(k) for k in ("scene", "scope", "period", "start_date", "end_date", "project_id"))


def validate(user, doc):
    require(isinstance(doc, dict) and doc.get("scene") == "summary", "请保存从总结中心生成的预览")
    sections = doc.get("sections")
    require(isinstance(sections, list) and len(sections) == len(SECTION_KEYS), "段落不完整")
    for key, item in zip(SECTION_KEYS, sections):
        require(
            isinstance(item, dict)
            and {"key", "label", "text"} <= set(item) <= {"key", "label", "text", "source"}
            and item["key"] == key,
            "段落格式无效",
        )
        item["text"] = text_field(item, "text", limit=50000, required=True)
    token = text_field(doc, "digest", limit=129, required=True)
    require(re.fullmatch(r"[a-f0-9]{64}\.[a-f0-9]{64}", token)
            and hmac.compare_digest(token, seal(user, doc, token[:64])), "总结依据已改变，请重新生成", 409)
    opt = summary_options(doc)
    authorize(user, opt)
    return opt


def is_stale(user, doc):
    if doc.get("scene") != "summary" or doc.get("converted_from"):
        return False
    return source_fingerprint(material(user, summary_options(doc))) != doc["digest"][:64]


def _extract_preview(sections):
    if not isinstance(sections, list):
        return ""
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        raw = (sec.get("text") or "").strip()
        if not raw or raw in ("暂无可核实记录。", "暂无可核实记录", "—"):
            continue
        for line in raw.splitlines():
            clean = line.strip().lstrip("- ").strip()
            if not clean or re.fullmatch(r"【[^【】]+】", clean) or re.fullmatch(r"「[^「」]+」", clean):
                continue
            compact = " ".join(clean.split())
            return compact[:68] + "…" if len(compact) > 68 else compact
    return ""


def list_item(row):
    return {
        "id": row.pk, "version": row.version, "scene": row.scene, "scope": row.scope, "project_id": row.project_id,
        "status": row.status, "updated_at": row.updated_at.isoformat(),
        "preview": _extract_preview(row.document.get("sections")),
        **{k: row.document[k] for k in ("title", "start_date", "end_date", "period")},
    }


def report_list(user):
    # History cards never need the full body or evidence for every previous report.
    keys = ("title", "start_date", "end_date", "period")
    rows = visible(user).order_by("-updated_at", "-pk").values(
        "id", "version", "scene", "scope", "project_id", "status", "updated_at",
        "document__sections", *("document__" + k for k in keys),
    )
    items = []
    for row in rows:
        sections = row.pop("document__sections", None)
        item = {k.removeprefix("document__"): v for k, v in row.items()}
        item["preview"] = _extract_preview(sections)
        items.append(item)
    return items


def quarterly_cards(user):
    # Read only the head for each period. Editions and evidence retain their own access checks.
    rows = QuarterlySummary.objects.filter(
        Q(owner=user, project=None) | Q(owner=None, project_id__in=allowed_projects(user).values("pk"))
    ).order_by("-year", "-quarter", "project_id").values(
        "year", "quarter", "project_id", "project__name", "final", "edition"
    )
    return [{
        "source": "quarterly", "year": row["year"], "quarter": row["quarter"],
        "scope": "project" if row["project_id"] else "personal", "project_id": row["project_id"],
        "status": "final" if row["final"] else "draft", "edition": row["edition"],
        "title": row["project__name"] or "个人季度总结",
    } for row in rows]


def create_report(user, data):
    require(set(data) == {"document", "request_id"}, "请提交生成的工作总结和请求编号")
    doc = data["document"]
    opt = validate(user, doc)
    key = text_field(data, "request_id", limit=100, required=True)
    require(re.fullmatch("[a-zA-Z0-9._-]+", key), "请求编号格式不正确")
    digest = fingerprint(doc)
    report, _ = WritingReport.objects.get_or_create(
        owner=user, request_id="manual:" + key,
        defaults={"scope": opt["scope"], "scene": "summary", "project_id": opt.get("project_id"),
                  "request_hash": digest, "document": doc},
    )
    require(report.request_hash == digest, "同一请求编号不能用于其他内容", 409)
    return report


def mutate_report(user, pk, data):
    action = choice(data, "action", "", ("save", "finalize", "revise", "delete", "convert"))
    require(set(data) <= {"version", "action", "document"}, "不支持的修改参数")
    current = visible(user).get(pk=pk)
    version(current, data)
    if action == "delete":
        require(current.status == "draft", "已定稿报告不能删除", 409)
    elif action == "convert":
        require(current.status == "draft" and current.scene != "summary", "仅自动草稿可转为可编辑工作总结", 409)
    else:
        require((current.status == "final") == (action == "revise"), "定稿不能原地修改", 409)
    doc = data.get("document", current.document)
    if action in ("revise", "delete", "convert"):
        if action == "revise":
            require(doc == current.document, "请先从定稿生成修订稿")
    elif current.scene == "summary":
        opt = validate(user, doc)
        # Allow switching writing style or layout in place on the same scope & period.
        require(scope_identity(opt) == scope_identity(summary_options(current.document)),
                "不能改变原有总结范围和周期", 409)
    else:
        require(isinstance(doc, dict) and isinstance(doc.get("sections"), list), "请核对草稿")
        # Triggered meeting/event drafts may only edit their own prose.
        changed = doc["sections"]
        doc = deepcopy(current.document)
        require(len(changed) == len(doc["sections"]), "段落不完整")
        for item, change in zip(doc["sections"], changed):
            require(isinstance(change, dict) and change.get("key") == item["key"], "请核对段落")
            item["text"] = text_field(change, "text", limit=50000, required=True)
    if action == "finalize":
        require(doc["period"] != "quarter" or doc["end_date"] < timezone.localdate().isoformat(),
                "季度结束后才能定稿", 409)
        require(not is_stale(user, doc), "工作数据已改变，请重新生成并核对后定稿", 409)
    # Never hold the report lock during historical aggregation or document rendering.
    with transaction.atomic():
        report = WritingReport.objects.select_for_update().get(owner=user, pk=pk)
        version(report, data)
        permit(visible(user).filter(pk=pk).exists())
        if action == "delete":
            report.document = {}
            report.project_id = None
            report.request_hash = ""
            report.status = "deleted"
            save_change(report)
            return report
        if action in ("convert", "revise"):
            base_key = f"{action}:{report.pk}"
            derived = WritingReport.objects.filter(
                Q(request_id=base_key) | Q(request_id__startswith=base_key + ":"), owner=user,
            )
            if action == "revise":
                existing_draft = derived.filter(status="draft").order_by("-pk").first()
                if existing_draft:
                    return existing_draft
            # Deleted copies still reserve their keys. Older prefix counts may have skipped numbers.
            keys = derived.values_list("request_id", flat=True)
            last = max((1 if key == base_key else int(key.rsplit(":", 1)[1]) for key in keys), default=0)
            req_key = base_key if last == 0 else f"{base_key}:{last + 1}"
        if action == "convert":
            converted = deepcopy(report.document)
            converted["converted_from"] = report.scene
            converted["scene"] = "summary"
            if converted.get("scope") not in ("personal", "project", "team"):
                converted["scope"] = "project" if report.project_id else "personal"
            if converted["scope"] == "project" and not converted.get("project_id"):
                converted["scope"] = "personal"
            converted["digest"] = seal(user, converted, source_fingerprint(converted))
            return WritingReport.objects.create(
                owner=user, request_id=req_key, scope=converted["scope"], scene="summary",
                project_id=converted.get("project_id") if converted["scope"] == "project" else None,
                request_hash=fingerprint(converted), document=converted,
            )
        if action == "revise":
            return WritingReport.objects.create(
                owner=user, request_id=req_key, scope=report.scope, scene=report.scene,
                project_id=report.project_id, request_hash=fingerprint(report.document),
                document=report.document,
            )
        report.document = doc
        if action == "finalize":
            report.status = "final"
        save_change(report)
    return report


@never_cache
@endpoint("GET POST DELETE")
def reports(request, data, pk=None, export=False):
    user = request.user
    if request.method == "GET" and pk is None:
        require(not request.GET or list(request.GET.lists()) == [("include_quarterly", ["1"])], "不支持查询参数")
        result = report_list(user)
        if request.GET:
            result.extend(quarterly_cards(user))
        verify_session(request)
        return result
    require(not request.GET, "不支持查询参数")
    if request.method == "DELETE":
        require(pk is not None and not export, "无效路径", 405)
        verify_session(request)
        mutate_report(user, pk, {**data, "action": "delete"})
        verify_session(request)
        return {"deleted": True}
    if request.method == "POST":
        require(not export, "请使用下载入口", 405)
        verify_session(request)
        row = mutate_report(user, pk, data) if pk else create_report(user, data)
    else:
        row = visible(user).get(pk=pk)
    if row.status == "deleted":
        verify_session(request)
        return {"deleted": True}
    if export:
        response = export_word({**row.document, "status": row.status, "edition": 0, "ended": True})
    else:
        response = {**list_item(row), "document": row.document, "stale": row.status == "draft" and is_stale(user, row.document)}
    verify_session(request)
    permit(visible(user).filter(pk=row.pk).exists())
    return response
