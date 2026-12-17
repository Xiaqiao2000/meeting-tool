from collections import defaultdict
import json
import os
from pathlib import Path
import re
from urllib.parse import quote
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .http import (
    Problem,
    audit,
    boolean,
    choice,
    endpoint,
    integer,
    manager,
    permit,
    require,
    save_change,
    stamp,
    text_field,
    version,
)
from .models import (
    Person, Project, ProjectEvent, ProjectNote, ProjectNoteAttachment, ProjectNoteMetadata,
    RemediationTask, Todo,
)


NOTE_CATEGORIES = ("architecture", "release", "troubleshooting", "onboarding", "other")
NOTE_CATEGORY_LABELS = {
    "architecture": "架构与链路",
    "release": "发布与变更",
    "troubleshooting": "排障经验",
    "onboarding": "交接必读",
    "other": "其他",
}
LINK_FIELDS = ("event_ids", "remediation_ids", "jira_keys")

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
DOC_MIME = {
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
    ".log": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".yaml": "application/yaml; charset=utf-8",
    ".yml": "application/yaml; charset=utf-8",
}
ALLOWED_MIME = {**IMAGE_MIME, **DOC_MIME}
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_NOTE = 10
STORAGE_KEY_RE = re.compile(r"^[0-9a-f]{32}\.[a-z0-9]{1,10}$")


def attachment_root():
    configured = getattr(settings, "OPS_NOTE_ATTACHMENT_DIR", None)
    if configured:
        return Path(configured)
    env_dir = os.environ.get("OPS_NOTE_ATTACHMENT_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parents[2] / ".local" / "note_attachments"


def attachment_path(storage_key):
    require(bool(STORAGE_KEY_RE.fullmatch(storage_key or "")), "附件记录无效", 404)
    root = attachment_root().resolve()
    target = (root / storage_key).resolve()
    require(target.parent == root, "附件路径无效", 404)
    return target


def remove_stored_file(storage_key):
    try:
        target = attachment_path(storage_key)
    except Exception:
        return
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def clean_filename(raw_name):
    base = Path((raw_name or "").replace("\\", "/")).name
    base = "".join(c for c in base if ord(c) >= 32 and ord(c) != 0x7F).strip()
    ext = Path(base).suffix.lower()
    require(ext in ALLOWED_MIME, "不支持的文件类型")
    stem = base[: -len(ext)].strip() or "attachment"
    max_stem = 200 - len(ext)
    filename = stem[:max_stem] + ext
    return filename, ext


def can_pin_note(user, project):
    return manager(user) or project.reporter_id == user.pk


def can_edit_note(user, project, note):
    return can_pin_note(user, project) or note.author_id == user.pk


def verify_note_actor(user):
    # The account may have been disabled or demoted while waiting for the project lock.
    permit(Person.objects.filter(pk=user.pk, username=user.username, role=user.role, is_active=True).exists())


def attachment_json(att):
    return {
        "id": att.pk,
        "filename": att.filename,
        "content_type": att.content_type,
        "size": att.size,
        "is_image": att.is_image,
        "uploader": att.uploader.username,
        "uploader_name": att.uploader.first_name or att.uploader.username,
        "created_at": stamp(att.created_at),
    }


def available_links(project_ids, requested=None):
    """Collect current, project-local targets. Shared incidents have one event ID per project."""
    choices = {pid: {"event_ids": {}, "remediation_ids": {}, "jira_keys": set()} for pid in project_ids}
    if not choices:
        return choices
    events = ProjectEvent.objects.filter(
        project_id__in=choices, project__deleted_at__isnull=True, project__group__kind="events"
    )
    tasks = RemediationTask.objects.all()
    linked = Todo.objects.filter(
        deleted=False, milestone__deleted=False, milestone__project_id__in=choices,
        milestone__project__deleted_at__isnull=True, jira_key__isnull=False,
    ).exclude(jira_key="")
    if requested is not None:
        # A search result page needs only the links on those notes. The picker requests all targets.
        ids = {key: {value for item in requested for value in item.get(key, [])} for key in LINK_FIELDS}
        if not any(ids.values()):
            return choices
        tasks = tasks.filter(Q(pk__in=ids["remediation_ids"]) | Q(jira__jira_key__in=ids["jira_keys"]))
        target_cases = tasks.values("remediation_id")
        events = events.filter(
            Q(pk__in=ids["event_ids"]) | Q(incident__jira_key__in=ids["jira_keys"])
            | Q(incident__remediation__pk__in=target_cases) | Q(private_remediation__pk__in=target_cases)
        )
        linked = linked.filter(jira_key__in=ids["jira_keys"])
    cases = defaultdict(list)
    for event in events.values("id", "project_id", "title", "occurred_at", "incident__jira_key",
                               "incident__remediation__id", "private_remediation__id"):
        pid = event["project_id"]
        targets = choices[pid]
        targets["event_ids"][event["id"]] = {"id": event["id"], "title": event["title"]}
        if requested is not None:
            targets["event_ids"][event["id"]]["occurred_at"] = stamp(event["occurred_at"])
        if event["incident__jira_key"]:
            targets["jira_keys"].add(event["incident__jira_key"])
        case_id = event["incident__remediation__id"] or event["private_remediation__id"]
        if case_id:
            cases[case_id].append((pid, event["id"]))
    tasks = tasks.filter(remediation_id__in=cases).order_by("pk").values(
        "id", "title", "plan", "remediation_id", "jira__jira_key"
    )
    for task in tasks:
        for pid, event_id in cases[task["remediation_id"]]:
            targets = choices[pid]
            targets["remediation_ids"][task["id"]] = {
                "id": task["id"], "title": task["title"], "plan": task["plan"], "event_id": event_id,
            }
            if task["jira__jira_key"]:
                targets["jira_keys"].add(task["jira__jira_key"])
    for pid, key in linked.values_list("milestone__project_id", "jira_key"):
        choices[pid]["jira_keys"].add(key)
    return choices


def note_metadata(note):
    metadata = getattr(note, "metadata", None)
    return {key: getattr(metadata, key, []) for key in ("tags", *LINK_FIELDS)}


def visible_links(values, choices):
    # Deleted targets and links from a former event group must not leak through history.
    return {key: [value for value in values.get(key, []) if value in choices.get(key, ())]
            for key in LINK_FIELDS}


def save_metadata(note, data):
    changes = {}
    for key in ("tags", *LINK_FIELDS):
        if key not in data:
            continue
        raw = data[key]
        limit = 10 if key == "tags" else 20
        require(isinstance(raw, list) and len(raw) <= limit, f"{key} 应为最多 {limit} 项的数组")
        if key in ("tags", "jira_keys"):
            length = 24 if key == "tags" else 100
            values = [text_field({key: item}, key, limit=length, required=True) for item in raw]
            require(all(value.isprintable() for value in values), f"{key} 含无效字符")
        else:
            values = [integer(value, key) for value in raw]
        changes[key] = list(dict.fromkeys(values))
    if not changes:
        return
    if any(changes.get(key) for key in LINK_FIELDS):
        choices = available_links([note.project_id], [changes])[note.project_id]
        for key in LINK_FIELDS:
            require(all(value in choices[key] for value in changes.get(key, [])),
                    "请选择本项目当前可见的事件、整改待办或 Jira 工单")
        # A shared task can be deleted through another project's view after our snapshot read.
        if changes.get("remediation_ids"):
            locked = list(RemediationTask.objects.select_for_update().filter(
                pk__in=changes["remediation_ids"]
            ).order_by("pk").values_list("pk", flat=True))
            require(len(locked) == len(changes["remediation_ids"]), "整改待办已删除，请刷新后重试", 409)
    metadata = getattr(note, "metadata", None) or ProjectNoteMetadata(note=note)
    for key, values in changes.items():
        setattr(metadata, key, values)
    metadata.save()


def note_rows(user):
    favorites = ProjectNote.objects.filter(pk=OuterRef("pk"), favorites=user)
    return (
        ProjectNote.objects.filter(deleted_at__isnull=True, project__deleted_at__isnull=True)
        .select_related("project", "author", "updated_by", "metadata")
        .annotate(is_favorite=Exists(favorites))
        .prefetch_related(Prefetch(
            "attachments",
            queryset=ProjectNoteAttachment.objects.select_related("uploader").order_by("created_at", "pk"),
        ))
        .order_by("-pinned", "-updated_at", "-pk")
    )


def matching_jira_notes(rows, keyword):
    # A stale JSON entry must not make a note searchable by a no-longer-visible ticket.
    candidates = rows.filter(metadata__jira_keys__icontains=keyword).order_by().values_list(
        "pk", "project_id", "metadata__jira_keys"
    )
    matches = {}
    term = keyword.casefold()
    for pk, pid, keys in candidates:
        selected = [key for key in keys if term in key.casefold()]
        if selected:
            matches[pk] = (pid, selected)
    if not matches:
        return []
    choices = available_links(
        {pid for pid, _ in matches.values()}, [{"jira_keys": keys} for _, keys in matches.values()]
    )
    return [pk for pk, (pid, keys) in matches.items() if not choices[pid]["jira_keys"].isdisjoint(keys)]


def filter_notes(rows, params, *, cross_project=False):
    category = params.get("category", "").strip()
    if category:
        require(category in NOTE_CATEGORIES, "category 取值无效")
        rows = rows.filter(category=category)
    tag = params.get("tag", "").strip()
    if tag:
        require(len(tag) <= 24, "标签最多 24 个字符")
        rows = rows.filter(metadata__tags__contains=[tag])
    if params.get("favorite") == "1":
        rows = rows.filter(is_favorite=True)
    if params.get("pinned") == "1":
        rows = rows.filter(pinned=True)
    keyword = params.get("q", "").strip()
    if keyword:
        require(len(keyword) <= 200, "搜索内容最多 200 个字符")
        matching_files = ProjectNoteAttachment.objects.filter(note_id=OuterRef("pk"), filename__icontains=keyword)
        query = Q(title__icontains=keyword) | Q(content__icontains=keyword)
        query |= Q(metadata__tags__icontains=keyword) | Exists(matching_files)
        query |= Q(pk__in=matching_jira_notes(rows, keyword))
        if cross_project:
            query |= Q(project__name__icontains=keyword)
        rows = rows.filter(query)
    return rows


def note_audit_data(note):
    return {
        "id": note.pk,
        "project_id": note.project_id,
        "title": note.title,
        "category": note.category,
        "content": note.content,
        "pinned": note.pinned,
        "author": note.author.username,
        "updated_by": note.updated_by.username if note.updated_by_id else "",
        "updated_at": stamp(note.updated_at),
        "version": note.version,
        "attachments": [att.filename for att in note.attachments.all()],
        **note_metadata(note),
    }


def note_list(rows, user):
    items = list(rows)
    choices = available_links({note.project_id for note in items}, [note_metadata(note) for note in items])
    return [note_json(note, user, note.project, choices=choices[note.project_id]) for note in items]


def note_json(note, user, project, *, attachments=None, choices=None):
    can_pin = can_pin_note(user, project)
    can_edit = can_pin or note.author_id == user.pk
    att_rows = attachments if attachments is not None else note.attachments.all()
    metadata = note_metadata(note)
    if choices is None:
        choices = available_links([project.pk], [metadata])[project.pk]
    links = visible_links(metadata, choices)
    return {
        "id": note.pk,
        "project_id": note.project_id,
        "project_name": project.name,
        "tags": metadata["tags"],
        "favorite": getattr(note, "is_favorite", False),
        **links,
        "events": [choices["event_ids"][eid] for eid in links["event_ids"]],
        "remediations": [choices["remediation_ids"][tid] for tid in links["remediation_ids"]],
        "title": note.title,
        "category": note.category,
        "content": note.content,
        "pinned": note.pinned,
        "author": note.author.username,
        "author_name": note.author.first_name or note.author.username,
        "updated_by": note.updated_by.username if note.updated_by_id else "",
        "updated_by_name": (note.updated_by.first_name or note.updated_by.username) if note.updated_by_id else "",
        "created_at": stamp(note.created_at),
        "updated_at": stamp(note.updated_at),
        "version": note.version,
        "can_edit": can_edit,
        "can_delete": can_edit,
        "can_pin": can_pin,
        "attachments": [attachment_json(att) for att in att_rows],
    }


@never_cache
@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def notes(request, data, project_id, pk=None):
    return _notes(request, data, project_id, pk, request.method)


def _notes(request, data, project_id, pk, method, *, with_files=False):
    permit(request.user.is_active)
    projects = Project.objects if method == "GET" else Project.objects.select_for_update()
    project = projects.get(pk=project_id)
    verify_note_actor(request.user)
    rows = note_rows(request.user).filter(project=project)
    if method == "GET":
        if pk is not None:
            return note_json(rows.get(pk=pk), request.user, project)
        return note_list(filter_notes(rows, request.GET), request.user)

    require((method == "POST") == (pk is None), "无效路径", 405)
    can_pin = can_pin_note(request.user, project)
    if method == "POST":
        permit(manager(request.user) or project.involves(request.user))
        pinned = boolean(data["pinned"], "pinned") if "pinned" in data else False
        if pinned:
            permit(can_pin)
        note = ProjectNote(
            project=project,
            title=text_field(data, "title", "", limit=80, required=True),
            category=choice(data, "category", "other", NOTE_CATEGORIES),
            content=text_field(data, "content", "", limit=10000, required=True),
            pinned=pinned,
            author=request.user,
            updated_by=request.user,
        )
        note.save()
        save_metadata(note, data)
        if with_files:
            return note, None
        audit(request.user, "create", note, after=note_audit_data(note))
        return note_json(note, request.user, project, attachments=[]), 201

    if with_files:
        rows = rows.prefetch_related(None)
    note = rows.select_for_update().get(pk=pk)
    permit(can_edit_note(request.user, project, note))
    version(note, data)
    before = note_audit_data(note)

    if method == "DELETE":
        note.deleted_at = timezone.now()
        note.updated_by = request.user
        save_change(note)
        audit(
            request.user,
            "delete",
            note,
            before=before,
            after={
                "project_id": note.project_id,
                "title": note.title,
                "category": note.category,
                "pinned": note.pinned,
            },
        )
        return None, 204

    if "pinned" in data:
        new_pinned = boolean(data["pinned"], "pinned")
        if new_pinned != note.pinned:
            permit(can_pin)
        note.pinned = new_pinned
    note.title = text_field(data, "title", note.title, limit=80, required=True)
    note.category = choice(data, "category", note.category, NOTE_CATEGORIES)
    note.content = text_field(data, "content", note.content, limit=10000, required=True)
    note.updated_by = request.user
    save_change(note)
    save_metadata(note, data)
    if with_files:
        return note, before
    audit(request.user, "update", note, before=before, after=note_audit_data(note))
    return note_json(note, request.user, project)


@never_cache
@endpoint("GET POST DELETE", json_body=False)
@transaction.atomic
def attachments(request, data, project_id, note_id, att_id=None):
    permit(request.user.is_active)
    require(0 < note_id <= 2**63 - 1, "记录不存在", 404)
    if att_id is not None:
        require(0 < att_id <= 2**63 - 1, "记录不存在", 404)
    method = request.method
    require((method == "POST") == (att_id is None), "无效路径", 405)

    projects = Project.objects if method == "GET" else Project.objects.select_for_update()
    project = projects.get(pk=project_id)
    notes_qs = ProjectNote.objects if method == "GET" else ProjectNote.objects.select_for_update()
    note = notes_qs.get(pk=note_id, project=project, deleted_at__isnull=True)
    verify_note_actor(request.user)

    if method == "GET":
        att = ProjectNoteAttachment.objects.select_related("uploader").get(pk=att_id, note=note)
        file_path = attachment_path(att.storage_key)
        require(file_path.is_file(), "附件文件不存在", 404)
        inline = request.GET.get("inline") == "1" and att.is_image
        disposition = "inline" if inline else "attachment"
        encoded_name = quote(att.filename, safe="")
        response = HttpResponse(file_path.read_bytes(), content_type=att.content_type)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{encoded_name}"
        return response

    permit(can_edit_note(request.user, project, note))

    before = note_audit_data(note)
    if method == "DELETE":
        _delete_file(request, project, note, att_id)
        note.updated_by = request.user
        save_change(note)
        audit(request.user, "update", note, before=before, after=note_audit_data(note))
        return None, 204

    files = request.FILES.getlist("file")
    require(len(files) == 1, "请选择一个上传文件")
    att = _add_file(request, project, note, files[0])
    try:
        note.updated_by = request.user
        save_change(note)
        audit(request.user, "update", note, before=before, after=note_audit_data(note))
    except Exception:
        remove_stored_file(att.storage_key)
        raise
    return attachment_json(att), 201


def _delete_file(request, project, note, att_id):
    att = ProjectNoteAttachment.objects.select_for_update().select_related("uploader").get(pk=att_id, note=note)
    storage_key = att.storage_key
    snapshot = {
        "id": att.pk,
        "project_id": project.pk,
        "note_id": note.pk,
        "title": note.title,
        "filename": att.filename,
        "size": att.size,
        "is_image": att.is_image,
    }
    audit(
        request.user,
        "delete",
        att,
        before=snapshot,
        after={
            "project_id": project.pk,
            "note_id": note.pk,
            "title": note.title,
            "filename": att.filename,
        },
    )
    att.delete()
    transaction.on_commit(lambda key=storage_key: remove_stored_file(key))


def _add_file(request, project, note, uploaded):
    filename, ext = clean_filename(uploaded.name)
    require(
        ProjectNoteAttachment.objects.filter(note=note).count() < MAX_ATTACHMENTS_PER_NOTE,
        f"单条留言最多上传 {MAX_ATTACHMENTS_PER_NOTE} 个附件",
    )
    if uploaded.size is not None:
        require(uploaded.size > 0, "上传文件不能为空")
        require(uploaded.size <= MAX_ATTACHMENT_BYTES, "单个附件大小不能超过 10MB")

    storage_key = f"{uuid4().hex}{ext}"
    root = attachment_root()
    root.mkdir(parents=True, exist_ok=True)
    target = attachment_path(storage_key)
    total_size = 0
    try:
        with target.open("wb") as dest:
            for chunk in uploaded.chunks():
                total_size += len(chunk)
                require(total_size <= MAX_ATTACHMENT_BYTES, "单个附件大小不能超过 10MB")
                dest.write(chunk)
        require(total_size > 0, "上传文件不能为空")
        att = ProjectNoteAttachment.objects.create(
            note=note,
            filename=filename,
            content_type=ALLOWED_MIME[ext],
            size=total_size,
            is_image=ext in IMAGE_MIME,
            storage_key=storage_key,
            uploader=request.user,
        )
        audit(
            request.user,
            "create",
            att,
            after={
                "id": att.pk,
                "project_id": project.pk,
                "note_id": note.pk,
                "title": note.title,
                "filename": att.filename,
                "size": att.size,
                "is_image": att.is_image,
            },
        )
    except Exception:
        remove_stored_file(storage_key)
        raise
    return att


@never_cache
@endpoint("POST", json_body=False)
def save_with_attachments(request, data, project_id):
    """Save the text and the attachment delta together, after the version check."""
    try:
        payload = json.loads(request.POST.get("note", ""))
    except ValueError:
        raise Problem("留言格式不正确") from None
    require(isinstance(payload, dict), "留言格式不正确")
    pk = integer(payload["id"], "id") if "id" in payload else None
    removed = payload.get("remove", [])
    files = request.FILES.getlist("file")
    require(isinstance(removed, list) and len(removed) <= MAX_ATTACHMENTS_PER_NOTE, "附件列表不正确")
    require(len(files) <= MAX_ATTACHMENTS_PER_NOTE, "单条留言最多上传 10 个附件")
    require(not removed or pk, "不能移除其他帖子的附件")
    removed = {integer(value, "attachment") for value in removed}
    stored = []
    try:
        with transaction.atomic():
            note, before = _notes(request, payload, project_id, pk, "PATCH" if pk else "POST", with_files=True)
            for att_id in sorted(removed):
                _delete_file(request, note.project, note, att_id)
            for uploaded in files:
                att = _add_file(request, note.project, note, uploaded)
                stored.append(att.storage_key)
            audit(request.user, "update" if pk else "create", note, before=before, after=note_audit_data(note))
            return note_json(note, request.user, note.project), 200 if pk else 201
    except Exception:
        # Database rollback cannot remove files already written by earlier parts.
        for key in stored:
            remove_stored_file(key)
        raise
