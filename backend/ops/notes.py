import json
import os
from pathlib import Path
import re
from urllib.parse import quote
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.utils import timezone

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
from .models import Project, ProjectNote, ProjectNoteAttachment


NOTE_CATEGORIES = ("architecture", "release", "troubleshooting", "onboarding", "other")
NOTE_CATEGORY_LABELS = {
    "architecture": "架构与链路",
    "release": "发布与变更",
    "troubleshooting": "排障经验",
    "onboarding": "交接必读",
    "other": "其他",
}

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
        "version": note.version,
    }


def note_json(note, user, project, *, attachments=None):
    can_pin = can_pin_note(user, project)
    can_edit = can_pin or note.author_id == user.pk
    att_rows = attachments if attachments is not None else note.attachments.all()
    return {
        "id": note.pk,
        "project_id": note.project_id,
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


@endpoint("GET POST PATCH DELETE")
@transaction.atomic
def notes(request, data, project_id, pk=None):
    return _notes(request, data, project_id, pk, request.method)


def _notes(request, data, project_id, pk, method, *, with_files=False):
    permit(request.user.is_active)
    projects = Project.objects if method == "GET" else Project.objects.select_for_update()
    project = projects.get(pk=project_id)
    att_prefetch = Prefetch(
        "attachments",
        queryset=ProjectNoteAttachment.objects.select_related("uploader").order_by("created_at", "pk"),
    )
    rows = (
        ProjectNote.objects.filter(project=project, deleted_at__isnull=True)
        .select_related("author", "updated_by")
        .prefetch_related(att_prefetch)
        .order_by("-pinned", "-updated_at", "-pk")
    )
    if method == "GET":
        if pk is not None:
            return note_json(rows.get(pk=pk), request.user, project)
        keyword = request.GET.get("q", "").strip()
        if keyword:
            rows = rows.filter(Q(title__icontains=keyword) | Q(content__icontains=keyword))
        category = request.GET.get("category", "").strip()
        if category:
            require(category in NOTE_CATEGORIES, "category 取值无效")
            rows = rows.filter(category=category)
        if request.GET.get("pinned") == "1":
            rows = rows.filter(pinned=True)
        return [note_json(row, request.user, project) for row in rows]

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
        after = note_audit_data(note)
        audit(request.user, "create", note, after=after)
        if with_files:
            return note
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
    after = note_audit_data(note)
    audit(request.user, "update", note, before=before, after=after)
    if with_files:
        return note
    return note_json(note, request.user, project)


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

    if method == "DELETE":
        _delete_file(request, project, note, att_id)
        note.updated_by = request.user
        save_change(note)
        return None, 204

    files = request.FILES.getlist("file")
    require(len(files) == 1, "请选择一个上传文件")
    att = _add_file(request, project, note, files[0])
    note.updated_by = request.user
    save_change(note)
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
            note = _notes(request, payload, project_id, pk, "PATCH" if pk else "POST", with_files=True)
            for att_id in sorted(removed):
                _delete_file(request, note.project, note, att_id)
            for uploaded in files:
                att = _add_file(request, note.project, note, uploaded)
                stored.append(att.storage_key)
            return note_json(note, request.user, note.project), 200 if pk else 201
    except Exception:
        # Database rollback cannot remove files already written by earlier parts.
        for key in stored:
            remove_stored_file(key)
        raise
