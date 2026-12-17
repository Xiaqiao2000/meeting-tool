from datetime import datetime, time

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from .http import (
    audit,
    manager,
    mobile_field,
    boolean,
    choice,
    date_field,
    endpoint,
    integer,
    permit,
    person,
    save_change,
    version,
    positive_query_int,
    require,
    text_field,
)
from .directory import ACCOUNT_PATTERN
from .login_encryption import issue_challenge, open_password
from .runtime_log import event
from .public_login import LoginLimit
from .jira_permissions import jira_account
from .audit_retention import visible_audits
from .models import Person, Project, ProjectGroup, Todo
from .projects import project_manager, write_todo
from .read import group_json, person_json, project_json, project_list, project_list_query
from .remediation import visible_tasks


def directory_rows(user):
    fields = ["username", "first_name", "role", "is_active", "department", "email"]
    if manager(user):
        fields.append("push_mobile")
    users = Person.objects.only(*fields)
    if not manager(user):
        users = users.exclude(role="pending")
    return [person_json(u, include_mobile=user.effective_role == "admin" or
                        (user.effective_role == "sre" and u.effective_role in ("pending", "member")))
            for u in users.order_by("username")]


def session_data(request):
    if not request.user.is_authenticated:
        return {"user": None, "auth_mode": settings.OPS_AUTH_MODE}
    result = {"user": person_json(request.user), "auth_mode": settings.OPS_AUTH_MODE}
    if request.user.role == "pending":
        return result
    result["feedback_url"] = settings.OPS_FEEDBACK_URL
    result["user"]["jira_account"] = jira_account(request.user.username, gateway=True)
    result["user"]["jira_sdk_account"] = jira_account(request.user.username, gateway=False)
    if request.GET.get("catalog") == "1":
        result["people"] = directory_rows(request.user)
        result["groups"] = [group_json(g) for g in ProjectGroup.objects.all()]
        if request.GET.get("view") == "projects":
            from .analytics import add_health

            with transaction.atomic():
                result["projects"] = add_health(project_list(project_list_query()), request.user)
    return result


@never_cache
@ensure_csrf_cookie
@endpoint("GET", public=True)
def session(request, data):
    return session_data(request)


@never_cache
@endpoint("POST", public=True)
def login_challenge(request, data):
    username = text_field(data, "username", limit=150, required=True)
    return issue_challenge(request, username)


@never_cache
@endpoint("POST", public=True)
def sign_in(request, data):
    username = text_field(data, "username", limit=150, required=True)
    limit = LoginLimit(request, username)
    limited = limit.response_if_limited()
    if limited is not None:
        return limited
    user = authenticate(request, username=username, password=open_password(request, data, username))
    if user and getattr(settings, "OPS_PUBLIC_EXISTING_ACCOUNTS", False) and user.username.casefold() == "admin":
        user = None
    if not user:
        limit.denied()
        event("web", "auth.denied", "WARNING")
    require(user, "账号或密码错误", 401)
    login(request, user)
    if user.backend == "ops.authentication.EmergencyBackend":
        audit(user, "emergency_login", user)
    elif user.backend == "ops.authentication.IntranetAdminBackend":
        audit(user, "emergency_login", user, after={"entry": "intranet"})
    elif user.backend == "ops.authentication.OfficeAdminBackend":
        audit(user, "emergency_login", user, after={"entry": "office_admin"})
    return session_data(request)


@endpoint("POST", allow_pending=True)
def sign_out(request, data):
    logout(request)
    return {}


@endpoint("GET")
def directory(request, data):
    return directory_rows(request.user)


def authorize_person_change(actor, target, fields, *, importing=False):
    permit(manager(actor))
    require(target.username.casefold() != "admin", "内置 admin 仅在管理主机维护", 403)
    if importing and fields.get("role") == "":
        fields.pop("role")
    assigning = not target.pk or (target.role == "pending" and importing)
    role = fields.get("role")
    if actor.role == "sre":
        permit((not target.pk or target.effective_role in ("pending", "member")) and role in (None, "member"))
        if assigning:
            fields["role"] = "member"
    elif assigning:
        require(bool(role), "请为新人员或待开通人员指定角色")
    if role is not None:
        require(role in ("sre", "member"), "可分配的角色为 SRE 和普通成员")
    if actor.pk == target.pk:
        require(fields.get("role", target.role) == target.role and fields.get("active", True),
                "请保留当前账号的角色和启用状态")


def unfinished_todos(user):
    return Todo.objects.filter(assignee=user, deleted=False, milestone__project__deleted_at__isnull=True).exclude(
        status="done"
    )


def pending_remediation(user):
    return visible_tasks().filter(assignee=user, done=False).exists()


def transfer_todos(request, target, rows):
    require(isinstance(rows, list), "请提供待办转交清单")
    require(not pending_remediation(target), "请先转交未完成的整改待办", 409)
    plan = {}
    for row in rows:
        require(isinstance(row, dict), "转交清单格式错误")
        pk = integer(row.get("id"), "id")
        require(pk not in plan, "转交清单包含重复待办")
        plan[pk] = row
    tasks = list(unfinished_todos(target).select_related("milestone").order_by("milestone__project_id", "pk"))
    require(plan.keys() == {t.pk for t in tasks}, "待办清单已变更，请重新发起停用", 409)
    grouped = {}
    for task in tasks:
        version(task, plan[task.pk])
        grouped.setdefault(task.milestone.project_id, []).append(task)
    # Lock projects in a stable order. Never replace the current followers
    # with a list from the browser.
    for pid, group in grouped.items():
        project = Project.objects.select_for_update().get(pk=pid)
        permit(project_manager(request.user, project))
        before = project_json(project)
        recipients = {}
        for task in group:
            name = plan[task.pk].get("assignee")
            require(isinstance(name, str) and name, "请选择接收人")
            if name not in recipients:
                user = person(name)
                require(user.pk != target.pk, "接收人不能是被停用人员")
                permit(request.user.effective_role == "admin" or user.username.casefold() != "admin")
                recipients[name] = user
        additions = [u for u in recipients.values() if u.username not in before["followers"]]
        if additions:
            project.followers.add(*additions)
            save_change(project)
            audit(request.user, "update", project, before=before, after=project_json(project))
        for task in group:
            row = plan[task.pk]
            write_todo(request, {"version": row["version"], "assignee": row["assignee"]}, task.pk, task.milestone)


def set_person_fields(u, data):
    u.first_name = text_field(data, "name", u.first_name, 150)
    u.department = text_field(data, "dept", u.department, 30)
    u.email = text_field(data, "email", u.email, 64)
    if u.email:
        validate_email(u.email)
    if "mobile" in data:
        u.push_mobile = mobile_field(data)
    if "role" in data:
        u.role = choice(data, "role", u.role, ("sre", "member"))
    active = boolean(data.get("active", u.is_active), "active")
    if not active and u.pk:
        require(not unfinished_todos(u).exists(), "请先转交未完成待办", 409)
        require(not pending_remediation(u), "请先转交未完成的整改待办", 409)
    u.is_active = active


@endpoint("POST")
@transaction.atomic
def people_import(request, data):
    permit(manager(request.user))
    rows = data.get("people")
    require(isinstance(rows, list) and 0 < len(rows) <= 1000, "请提供人员清单")
    names = {}
    for row in rows:
        require(isinstance(row, dict), "人员格式无效")
        name = text_field(row, "id", limit=150, required=True)
        require(ACCOUNT_PATTERN.fullmatch(name), "域账号格式错误")
        require(name.casefold() not in names, "人员清单包含重复账号")
        names[name.casefold()] = name
    # Lock all targets before the first snapshot read of their unfinished work.
    targets = Person.objects.select_for_update().filter(username__in=names.values()).order_by("pk")
    existing = {user.username.casefold(): user for user in targets}
    for name, row in zip(names.values(), rows):
        u = existing.get(name.casefold())
        if not u:
            u = Person(username=name)
            u.set_unusable_password()
        authorize_person_change(request.user, u, row, importing=True)
        before = person_json(u, include_mobile=True) if u.pk else None
        if isinstance(row.get("mobile"), str) and not row["mobile"].strip():
            row.pop("mobile")
        set_person_fields(u, row)
        u.save()
        audit(request.user, "import", u, before=before, after=person_json(u, include_mobile=True))
    return {"count": len(rows)}


@endpoint("GET PATCH")
@transaction.atomic
def person_update(request, data, username):
    permit(manager(request.user))
    if request.method == "GET":
        target = Person.objects.get(username=username)
        authorize_person_change(request.user, target, {"active": False})
        return {"pending_remediation": pending_remediation(target)}
    u = Person.objects.select_for_update().get(username=username)
    authorize_person_change(request.user, u, data)
    if "mobile" in data and "previous_mobile" in data:
        require(data["previous_mobile"] == u.push_mobile, "手机号已变更，请刷新后重试", 409)
    before = person_json(u, include_mobile=True)
    if "transfers" in data:
        require(data.get("active") is False, "仅停用人员时可批量转交待办")
        transfer_todos(request, u, data["transfers"])
    set_person_fields(u, data)
    u.save()
    after = person_json(u, include_mobile=True)
    audit(request.user, "update", u, before=before, after=after)
    return after


@endpoint("GET POST PATCH")
@transaction.atomic
def groups(request, data, pk=None):
    if request.method == "GET":
        return [group_json(g) for g in ProjectGroup.objects.all()]
    permit(manager(request.user))
    require((request.method == "POST") == (pk is None), "无效路径", 405)
    g = ProjectGroup.objects.select_for_update().get(pk=pk) if pk else ProjectGroup()
    before = group_json(g) if pk else None
    g.name = text_field(data, "name", g.name, 60, True)
    g.order = integer(data.get("order", g.order), "order", 0, 2**32 - 1)
    g.active = boolean(data.get("active", g.active), "active")
    if g.kind == "events":
        require(g.name == "事件维护" and g.active, "事件维护是内置启用分组，可调整排序")
    g.save()
    audit(
        request.user,
        "update" if pk else "create",
        g,
        before=before,
        after=group_json(g),
    )
    return group_json(g), 200 if pk else 201


@never_cache
@endpoint("GET")
def audit_log(request, data):
    permit(manager(request.user))
    rows = visible_audits().order_by("-pk")
    limit = positive_query_int(request.GET.get("limit", "500"), "limit")
    require(limit <= 500, "每次最多读取 500 条审计记录")
    if "before_id" in request.GET:
        rows = rows.filter(pk__lt=positive_query_int(request.GET["before_id"], "before_id"))
    for k in ("actor", "action", "object_type", "result"):
        if request.GET.get(k):
            rows = rows.filter(**{k: request.GET[k]})
    for key, lookup, boundary in (("start_date", "at__gte", time.min), ("end_date", "at__lte", time.max)):
        if request.GET.get(key):
            day = date_field(request.GET[key])
            rows = rows.filter(**{lookup: timezone.make_aware(datetime.combine(day, boundary))})
    return list(
        rows.values(
            "id",
            "at",
            "actor",
            "action",
            "object_type",
            "object_id",
            "before",
            "after",
            "result",
        )[:limit]
    )
