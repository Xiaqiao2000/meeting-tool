"""Search, private bookmarks, revision history and handover for project notes."""
from django.db import transaction
from django.views.decorators.cache import never_cache

from .http import boolean, endpoint, permit, positive_query_int, require, stamp
from .knowledge_search import concepts, explain_match, ranked_notes
from .models import Audit, Project, ProjectNote, WorkHistory
from .notes import (
    LINK_FIELDS,
    NOTE_CATEGORY_LABELS,
    available_links,
    can_edit_note,
    filter_notes,
    note_audit_data,
    note_list,
    note_rows,
    verify_note_actor,
    visible_links,
)


@never_cache
@endpoint("GET")
@transaction.atomic
def search(request, data):
    verify_note_actor(request.user)
    params = request.GET
    rows = note_rows(request.user)
    if params.get("project_id"):
        rows = rows.filter(project_id=positive_query_int(params["project_id"], "project_id"))
    query = params.get("q", "").strip()
    terms = []
    if query and params.get("smart") == "1":
        filters = params.copy()
        filters.pop("q")
        terms = concepts(query)
        rows = ranked_notes(filter_notes(rows, filters), terms, query)
    else:
        rows = filter_notes(rows, params, cross_project=True)
    page = positive_query_int(params.get("page", "1"), "page")
    size = positive_query_int(params.get("page_size", "20"), "page_size")
    require(size <= 100, "每页最多 100 项")
    total = rows.count()
    page = min(page, max(1, (total + size - 1) // size))
    offset = (page - 1) * size
    items = note_list(rows[offset:offset + size], request.user)
    if terms:
        for item in items:
            explain_match(item, terms)
    return {
        "items": items,
        "total": total, "page": page, "page_size": size,
    }


@never_cache
@endpoint("GET")
@transaction.atomic
def options(request, data, project_id):
    verify_note_actor(request.user)
    project = Project.objects.get(pk=project_id)
    choices = available_links([project.pk])[project.pk]
    return {
        "events": list(choices["event_ids"].values()),
        "remediations": list(choices["remediation_ids"].values()),
        "jira_keys": sorted(choices["jira_keys"]),
    }


@never_cache
@endpoint("POST")
@transaction.atomic
def favorite(request, data, project_id, pk):
    permit(request.user.is_active)
    require(data.keys() == {"favorite"}, "请指定收藏状态")
    selected = boolean(data["favorite"], "favorite")
    project = Project.objects.select_for_update().get(pk=project_id)
    verify_note_actor(request.user)
    note = ProjectNote.objects.select_for_update().get(pk=pk, project=project, deleted_at__isnull=True)
    if selected:
        note.favorites.add(request.user)
    else:
        note.favorites.remove(request.user)
    return {"favorite": selected}


def collect_versions(note, records, versions):
    for record in records:
        for after, snapshot in ((False, record.before), (True, record.after)):
            if not isinstance(snapshot, dict) or snapshot.get("project_id") != note.project_id or snapshot.get("id") != note.pk:
                continue
            version = snapshot.get("version")
            if type(version) is not int or not 0 < version < note.version:
                continue
            if not {"title", "content", "category", "pinned"} <= snapshot.keys():
                continue
            # An old "before" value is useful when an edit predates its first available audit.
            # Its change time is not the timestamp of the later edit.
            if after:
                versions[version] = {**snapshot, "updated_at": snapshot.get("updated_at") or stamp(record.at)}
            elif version not in versions:
                versions[version] = snapshot


def preserve_revisions(rows):
    """Move only prior knowledge editions to business history before audit expiry."""
    edits = {}
    for row in rows:
        if (row.object_type == "ProjectNote" and row.result == "success"
                and row.action in ("create", "update") and row.object_id.isdecimal()
                and len(row.object_id) <= 19 and 0 < int(row.object_id) < 2**63):
            edits.setdefault(int(row.object_id), []).append(row)
    if not edits:
        return
    saved = {}
    for pk, item in WorkHistory.objects.filter(kind="note_version", record_id__in=edits).values_list(
        "record_id", "snapshot"
    ):
        saved.setdefault(pk, set()).add(item["version"])
    fields = ("id", "project_id", "version", "title", "content", "category", "pinned", "tags",
              "author", "updated_by", "updated_at", "attachments", *LINK_FIELDS)
    facts = []
    notes = ProjectNote.objects.filter(pk__in=edits, deleted_at__isnull=True).only("project_id", "version")
    for note in notes:
        versions = {}
        collect_versions(note, edits[note.pk], versions)
        for version, item in versions.items():
            if version not in saved.get(note.pk, ()):
                facts.append(WorkHistory(
                    kind="note_version", record_id=note.pk, project_id=note.project_id, at=edits[note.pk][-1].at,
                    snapshot={key: item[key] for key in fields if key in item},
                ))
    WorkHistory.objects.bulk_create(facts, batch_size=100)


def revisions(note):
    history = WorkHistory.objects.filter(kind="note_version", record_id=note.pk, project_id=note.project_id)
    versions = {item["version"]: item for item in history.values_list("snapshot", flat=True)
                if item["version"] < note.version}
    records = Audit.objects.filter(
        object_type="ProjectNote", object_id=str(note.pk),
        action__in=("create", "update"), result="success",
    ).order_by("pk")
    collect_versions(note, records, versions)
    versions[note.version] = note_audit_data(note)
    choices = available_links([note.project_id], versions.values())[note.project_id]
    return [
        {
            "version": version, "at": row.get("updated_at"),
            "editor": row.get("updated_by") or row.get("author", ""),
            "title": row["title"], "content": row["content"], "category": row["category"],
            "pinned": row["pinned"], "tags": row.get("tags", []),
            "attachments": row.get("attachments", []), "attachments_known": "attachments" in row,
            **visible_links(row, choices),
        }
        for version, row in sorted(versions.items(), reverse=True)
    ]


@never_cache
@endpoint("GET")
@transaction.atomic
def history(request, data, project_id, pk):
    permit(request.user.is_active)
    note = note_rows(request.user).get(project_id=project_id, pk=pk)
    verify_note_actor(request.user)
    permit(can_edit_note(request.user, note.project, note))
    return revisions(note)


def handover_data(project, user):
    items = note_list(note_rows(user).filter(project=project), user)
    items.sort(key=lambda item: (item["category"] != "onboarding", not item["pinned"]))
    reporter = project.reporter.first_name or project.reporter.username
    followers = [person.first_name or person.username for person in project.followers.order_by("pk")]
    lines = [
        f"{project.name} · 项目交接资料",
        f"汇报人　{reporter}",
        f"跟进人　{'、'.join(followers) or '暂未分配'}",
        f"项目风险　{project.risk or '暂未填写'}",
    ]
    for index, item in enumerate(items, 1):
        label = NOTE_CATEGORY_LABELS[item["category"]]
        lines.extend(["", f"{index}. 【{label}】{item['title']}", item["content"]])
        for heading, values in (
            ("标签", item["tags"]),
            ("关联事件", [row["title"] for row in item["events"]]),
            ("整改待办", [row["title"] for row in item["remediations"]]),
            ("Jira", item["jira_keys"]),
            ("附件", [row["filename"] for row in item["attachments"]]),
        ):
            if values:
                lines.append(f"{heading}　{'、'.join(values)}")
    return {
        "project_id": project.pk, "project_name": project.name,
        "reporter": reporter, "followers": followers, "risk": project.risk,
        "counts": {
            "notes": len(items), "attachments": sum(len(row["attachments"]) for row in items),
            "pinned": sum(row["pinned"] for row in items),
        },
        "items": items, "text": "\n".join(lines),
    }


@never_cache
@endpoint("GET")
@transaction.atomic
def handover(request, data, project_id):
    verify_note_actor(request.user)
    project = Project.objects.select_related("reporter").get(pk=project_id)
    return handover_data(project, request.user)
