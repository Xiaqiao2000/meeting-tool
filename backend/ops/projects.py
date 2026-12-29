import re

from django.db import transaction
from django.db.models import Case, F, IntegerField, Max, Q, Value, When
from django.utils import timezone

from .http import (
    audit,
    boolean,
    choice,
    date_field,
    dates,
    endpoint,
    integer,
    local_date_bounds,
    manager,
    people,
    permit,
    person,
    positive_query_int,
    require,
    save_change,
    stamp,
    text_field,
    version,
)
from .jira_permissions import can_manage_jira
from .models import (
    Incident, JiraJob, Meeting, Milestone, Person, Project, ProjectEvent, ProjectGroup, RemediationJira,
    RemediationTask, Todo,
)
from .read import (
    agenda_locked_at,
    group_json,
    milestone_json,
    project_detail,
    project_json,
    project_list,
    project_list_query,
    projects_query,
    todo_json,
    todos_query,
)
from .runtime_log import request_id


def project_manager(user, project):
    return user.effective_role == "admin" or (user.effective_role == "sre" and project.involves(user))


def can_manage_project(user, project):
    return project.reporter_id == user.pk or project_manager(user, project)


@endpoint("GET")
def timeline(request, data, pk):
    require(Project.objects.filter(pk=pk).exists(), "项目不存在", 404)
    snapshots = Meeting.objects.filter(status="ended", voided_at__isnull=True).filter(
        Q(snapshot__projects__contains=[{"id": pk}])
        | Q(snapshot__projects__contains=[{"id": str(pk)}])
    ).values_list("snapshot", flat=True)
    result = []
    for snapshot in snapshots.iterator(chunk_size=32):
        project = next(p for p in snapshot["projects"] if str(p.get("id")) == str(pk))
        row = {k: snapshot.get(k) for k in ("id", "kind", "title", "host", "start_date", "end_date", "scheduled_at")}
        row["project"] = {k: project.get(k) for k in ("reporter", "reporter_name", "report", "stats")}
        result.append(row)
    return result


def check_meeting(data, project_id):
    if data.get("meeting_id") is None:
        return None
    meeting = Meeting.objects.select_for_update().get(
        pk=integer(data["meeting_id"], "meeting_id"), voided_at__isnull=True
    )
    require(meeting.status != "ended", "会议已结束", 409)
    if meeting.status != "draft":
        require(any(row["project_id"] == project_id for row in meeting.agenda), "项目不在本场议程")
    return meeting


def is_live_host(meeting, user):
    return meeting is not None and meeting.status == "live" and meeting.host_id == user.pk


def check_project_type_change(project, previous_kind, linked_ids):
    kind = project.group.kind if project.group_id else "standard"
    if previous_kind == kind:
        return
    if kind == "events":
        active = Todo.objects.filter(milestone__project=project, milestone__deleted=False, deleted=False)
        require(not active.exclude(status="done").exists(), "请先处理未完成的普通待办，再切换为事件项目", 409)
        require(not active.exclude(sync_state__in=("unlinked", "synced")).exists(),
                "请先处理普通待办的 Jira 同步任务", 409)
        return

    elsewhere = ProjectEvent.objects.filter(
        incident_id__in=linked_ids, project__deleted_at__isnull=True, project__group__kind="events"
    ).exclude(project=project).order_by().values("incident_id")
    losing_access = RemediationTask.objects.filter(
        Q(remediation__manual_event__project=project) |
        (Q(remediation__incident_id__in=linked_ids) & ~Q(remediation__incident_id__in=elsewhere))
    )
    require(not losing_access.filter(done=False).exists(), "请先处理仅此项目可见的未完成整改待办", 409)
    require(not RemediationJira.objects.filter(
        Q(payload__project_id=project.pk) | Q(task__in=losing_access),
        state__in=("queued", "running", "failed", "uncertain"),
    ).exists(), "请先处理整改待办的 Jira 同步任务", 409)


@endpoint("GET POST PATCH DELETE")
def projects(request, data, pk=None):
    if request.method == "DELETE":
        permit(request.user.effective_role == "admin")
        require(pk is not None, "请选择项目")
    elif request.method != "GET":
        require((request.method == "POST") == (pk is None), "无效路径", 405)
    linked_ids = None
    changing_group = request.method == "PATCH" and ("group_id" in data or "group_name" in data)
    if request.method == "DELETE" or changing_group:
        # Discover lock targets outside the transaction. Under REPEATABLE READ an
        # earlier consistent read would keep seeing links removed while waiting.
        linked_ids = _incident_ids(pk)
    return _projects(request, data, pk, linked_ids)


def has_sprint_details(scope):
    return isinstance(scope, dict) and any(
        scope.get(key) for key in ("milestone_ids", "todo_ids", "event_ids", "event_plans", "task_ids")
    )


def _parse_sprint_scope(raw, project):
    if raw is None:
        return {}
    require(isinstance(raw, dict), "sprint_scope 应为对象")
    allowed = {"event_ids", "event_plans", "task_ids", "milestone_ids", "todo_ids", "order"}
    require(set(raw.keys()) <= allowed, "sprint_scope 包含不支持的字段")

    cleaned = {}
    if "order" in raw and raw["order"] is not None:
        cleaned["order"] = integer(raw["order"], "order", 0, 10000)

    is_events = bool(project.group_id and project.group.kind == "events")
    incompatible = {"milestone_ids", "todo_ids"} if is_events else {"event_ids", "event_plans", "task_ids"}
    require(all(raw.get(key, []) == [] for key in incompatible), "冲刺明细范围与项目类型不符")
    if is_events:
        ev_raw = raw.get("event_ids", [])
        require(isinstance(ev_raw, list) and len(ev_raw) <= 200, "event_ids 应为不超过 200 项的列表")
        event_ids = list(dict.fromkeys(integer(v, "event_ids") for v in ev_raw))

        plans_raw = raw.get("event_plans", [])
        require(isinstance(plans_raw, list) and len(plans_raw) <= 200, "event_plans 应为不超过 200 项的列表")
        event_plans = []
        seen_plans = set()
        for entry in plans_raw:
            require(isinstance(entry, dict), "event_plans 项格式错误")
            eid = integer(entry.get("event_id"), "event_id")
            plan = entry.get("plan")
            require(plan in ("short", "long"), "plan 应为 short 或 long")
            key = (eid, plan)
            if key not in seen_plans:
                seen_plans.add(key)
                event_plans.append({"event_id": eid, "plan": plan})

        tasks_raw = raw.get("task_ids", [])
        require(isinstance(tasks_raw, list) and len(tasks_raw) <= 500, "task_ids 应为不超过 500 项的列表")
        task_pairs = []
        seen_tasks = set()
        for entry in tasks_raw:
            require(isinstance(entry, dict), "task_ids 项格式错误")
            eid = integer(entry.get("event_id"), "event_id")
            tid = integer(entry.get("task_id"), "task_id")
            key = (eid, tid)
            if key not in seen_tasks:
                seen_tasks.add(key)
                task_pairs.append({"event_id": eid, "task_id": tid})

        if not project.pk:
            require(
                not (event_ids or event_plans or task_pairs),
                "新建项目尚无子事件，不能预设冲刺明细范围",
            )
        if project.pk:
            all_eids = set(event_ids) | {p["event_id"] for p in event_plans} | {t["event_id"] for t in task_pairs}
            if all_eids:
                ev_rows = list(
                    ProjectEvent.objects.filter(project=project, pk__in=all_eids).select_related(
                        "incident__remediation", "private_remediation"
                    )
                )
                require(len(ev_rows) == len(all_eids), "所选子事件不存在或不属于本项目")
                if task_pairs or event_plans:
                    case_by_ev = {}
                    for ev in ev_rows:
                        case = getattr(ev.incident, "remediation", None) if ev.incident_id else getattr(ev, "private_remediation", None)
                        if case:
                            case_by_ev[ev.pk] = case.pk
                if event_plans:
                    available = set(RemediationTask.objects.filter(
                        remediation_id__in=case_by_ev.values()
                    ).values_list("remediation_id", "plan").distinct())
                    require(all((case_by_ev.get(eid), plan) in available for eid, plan in seen_plans),
                            "所选整改阶段已无待办，请重新编排")
                if task_pairs:
                    req_tids = {t["task_id"] for t in task_pairs}
                    rem_by_tid = dict(
                        RemediationTask.objects.filter(pk__in=req_tids).values_list("pk", "remediation_id")
                    )
                    for pair in task_pairs:
                        expected_case = case_by_ev.get(pair["event_id"])
                        require(
                            expected_case is not None and rem_by_tid.get(pair["task_id"]) == expected_case,
                            "所选整改待办不存在或不属于对应子事件",
                        )

        if event_ids:
            cleaned["event_ids"] = event_ids
        if event_plans:
            cleaned["event_plans"] = event_plans
        if task_pairs:
            cleaned["task_ids"] = task_pairs
    else:
        ms_raw = raw.get("milestone_ids", [])
        require(isinstance(ms_raw, list) and len(ms_raw) <= 200, "milestone_ids 应为不超过 200 项的列表")
        milestone_ids = list(dict.fromkeys(integer(v, "milestone_ids") for v in ms_raw))

        todo_raw = raw.get("todo_ids", [])
        require(isinstance(todo_raw, list) and len(todo_raw) <= 500, "todo_ids 应为不超过 500 项的列表")
        todo_ids = list(dict.fromkeys(integer(v, "todo_ids") for v in todo_raw))

        if not project.pk:
            require(
                not (milestone_ids or todo_ids),
                "新建项目尚无里程碑或待办，不能预设冲刺明细范围",
            )
        if project.pk:
            if milestone_ids:
                valid_ms = set(
                    Milestone.objects.filter(project=project, deleted=False, pk__in=milestone_ids).values_list("pk", flat=True)
                )
                require(len(valid_ms) == len(milestone_ids), "所选里程碑不存在或不属于本项目")
            if todo_ids:
                valid_todos = set(
                    Todo.objects.filter(
                        milestone__project=project, milestone__deleted=False, deleted=False, pk__in=todo_ids
                    ).values_list("pk", flat=True)
                )
                require(len(valid_todos) == len(todo_ids), "所选待办不存在或不属于本项目")

        if milestone_ids:
            cleaned["milestone_ids"] = milestone_ids
        if todo_ids:
            cleaned["todo_ids"] = todo_ids

    return cleaned


def _incident_ids(project_id):
    return list(ProjectEvent.objects.filter(project_id=project_id, incident_id__isnull=False)
                .order_by("incident_id").values_list("incident_id", flat=True))


@transaction.atomic
def _projects(request, data, pk, linked_ids):
    if request.method == "GET":
        from .analytics import add_health

        if pk:
            return add_health([project_detail(projects_query().get(pk=pk))], request.user)[0]
        if request.GET.get("deleted") == "1":
            permit(request.user.effective_role == "admin")
            return project_list(project_list_query(Project.all_objects.filter(deleted_at__isnull=False)))
        start, end = (date_field(request.GET.get(key)) for key in ("event_start_date", "event_end_date"))
        require(not (start and end and start > end), "开始日期晚于结束日期")
        event_filter = Q()
        if start:
            event_filter &= Q(events__occurred_at__gte=local_date_bounds(start, start)[0])
        if end:
            event_filter &= Q(events__occurred_at__lt=local_date_bounds(end, end)[1])
        qs = project_list_query(event_filter=event_filter or None)
        for field in (
            "status",
            "group_id",
            "reporter__username",
            "followers__username",
        ):
            key = field.split("__")[0]
            if request.GET.get(key):
                value = request.GET[key]
                if key == "group_id":
                    value = positive_query_int(value, "group_id")
                qs = qs.filter(**{field: value})
        if request.GET.get("q"):
            qs = qs.filter(name__icontains=request.GET["q"])
        return add_health(project_list(qs), request.user)
    if pk:
        project = Project.objects.select_for_update().get(pk=pk)
        if linked_ids is not None and (request.method == "DELETE" or "group_name" in data
                                       or data.get("group_id") != project.group_id):
            list(Incident.objects.select_for_update().filter(pk__in=linked_ids)
                 .order_by("pk").values_list("pk", flat=True))
            require(linked_ids == _incident_ids(pk), "项目关联事件已变化，请刷新后重试", 409)
    if request.method == "DELETE":
        version(project, data)
        meetings = Meeting.objects.filter(voided_at__isnull=True).exclude(status="ended")
        require(not meetings.filter(agenda__contains=[{"project_id": pk}]).exists(),
                "项目在未结束会议的议程中，请先处理会议", 409)
        pending_states = ("queued", "running", "uncertain")
        require(not JiraJob.objects.filter(todo__milestone__project=project, state__in=pending_states).exists()
                and not RemediationJira.objects.filter(payload__project_id=pk, state__in=pending_states).exists(),
                "项目有待处理的 Jira 同步任务", 409)
        project.deleted_at = timezone.now()
        save_change(project)
        audit(request.user, "delete", project, before={"name": project.name, "status": project.status})
        return None, 204
    p = project if pk else Project(reporter=request.user)
    permit(can_manage_project(request.user, p) if pk else manager(request.user))
    if pk:
        version(p, data)
    reporter = person(data["reporter"]) if "reporter" in data else p.reporter
    followers = people(data.get("followers")) if "followers" in data or not pk else None
    if not pk and request.user.effective_role == "sre":
        require(reporter.pk == request.user.pk or request.user in (followers or ()),
                "新建项目时您须担任汇报人或跟进人", 403)
    if request.user.effective_role != "admin":
        require(reporter.username != "admin" or pk and reporter.pk == p.reporter_id,
                "不能选择内置管理员", 403)
        if followers and any(u.username == "admin" for u in followers):
            require(pk and p.followers.filter(username="admin").exists(), "不能选择内置管理员", 403)
    before = project_json(p) if pk else None
    p.name = text_field(data, "name", p.name, 40, True)
    p.risk = text_field(data, "risk", p.risk)
    old_status = p.status
    p.status = choice(data, "status", p.status, ("not_started", "active", "completed", "paused"))
    archived = ("completed", "paused")
    if p.status in archived and old_status not in archived:
        p.archived_at = timezone.now()
    elif p.status not in archived:
        p.archived_at = None
    p.reporter = reporter
    if "group_name" in data:
        permit(manager(request.user))
        require(data.get("group_id") is None, "请选择已有分组或填写新分组名称")
        group_name = text_field(data, "group_name", limit=60, required=True)
        group, created = ProjectGroup.objects.get_or_create(
            name=group_name,
            defaults={"order": lambda: (ProjectGroup.objects.aggregate(last=Max("order"))["last"] or 0) + 1},
        )
        require(group.active, "同名分组已停用，请在后台启用或更换名称", 409)
        require(group.kind == "standard", "事件项目请从列表选择内置事件组")
        if created:
            audit(request.user, "create", group, after=group_json(group))
        p.group = group
    elif "group_id" in data:
        gid = data["group_id"]
        if gid != p.group_id:
            p.group = (
                ProjectGroup.objects.get(pk=integer(gid, "group_id"), active=True)
                if gid is not None
                else None
            )
    if before:
        check_project_type_change(p, before["group_kind"], linked_ids)
    if "event_system_ids" in data:
        systems = data["event_system_ids"]
        require(isinstance(systems, list) and len(systems) <= 100 and all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", v) for v in systems
        ), "系统标识须为字母、数字、点、下划线或短横线")
        require(not systems or p.group_id and p.group.kind == "events", "仅事件项目可设置采集系统")
        p.event_system_ids = list(dict.fromkeys(systems))
    if not p.group_id or p.group.kind != "events":
        p.event_system_ids = []
    previous_dates = p.start_date, p.end_date
    dates(p, data)
    if "sprint_active" in data:
        p.sprint_active = boolean(data["sprint_active"], "sprint_active")
    if "sprint_target_date" in data:
        p.sprint_target_date = date_field(data["sprint_target_date"])
    if "sprint_scope" in data:
        p.sprint_scope = _parse_sprint_scope(data["sprint_scope"], p)
    elif before and has_sprint_details(p.sprint_scope):
        next_kind = p.group.kind if p.group_id else "standard"
        if before["group_kind"] != next_kind:
            # The old selection no longer applies. Do not implicitly select the entire new project.
            p.sprint_active = False
            p.sprint_scope = {}
    if (
        p.start_date
        and p.sprint_target_date
        and p.sprint_target_date < p.start_date
        and not p.sprint_active
        and "sprint_target_date" not in data
    ):
        p.sprint_target_date = None
    require(
        not (p.start_date and p.sprint_target_date and p.sprint_target_date < p.start_date),
        "冲刺目标日不能早于项目开始日期",
    )
    if pk and previous_dates != (p.start_date, p.end_date):
        outside = Q()
        if p.start_date:
            outside |= Q(start_date__lt=p.start_date) | Q(end_date__lt=p.start_date)
        if p.end_date:
            outside |= Q(start_date__gt=p.end_date) | Q(end_date__gt=p.end_date)
        if outside:
            conflict = Milestone.objects.filter(outside, project=p, deleted=False).order_by("pk").first()
            if conflict:
                require(False, f"里程碑「{conflict.title}」超出调整后的项目周期，请先调整里程碑日期")
    if pk:
        save_change(p)
    else:
        p.save()
    if followers is not None:
        require(
            not todos_query()
            .filter(milestone__project=p)
            .exclude(status="done")
            .exclude(assignee__in=followers)
            .exists(),
            "请先转交被移出跟进人的未完成待办",
            409,
        )
        p.followers.set(followers)
    audit(
        request.user,
        "update" if pk else "create",
        p,
        before=before,
        after=project_json(p),
    )
    if not pk and p.event_system_ids and p.start_date and p.end_date:
        for system in p.event_system_ids:
            audit(request.user, "initial_collect", p, result="queued", after={
                "system_id": system, "start_date": p.start_date.isoformat(), "end_date": p.end_date.isoformat(),
            })
    return project_json(p), 200 if pk else 201


@endpoint("POST")
@transaction.atomic
def restore_project(request, data, pk):
    permit(request.user.effective_role == "admin")
    project = Project.all_objects.select_for_update().get(pk=pk, deleted_at__isnull=False)
    version(project, data)
    project.deleted_at = None
    save_change(project)
    audit(request.user, "restore", project, after={"name": project.name, "status": project.status})
    return project_json(project)


@endpoint("GET POST PATCH DELETE")
def milestones(request, data, pk=None):
    if request.method == "GET":
        rows = (
            Milestone.objects.filter(deleted=False, project__deleted_at__isnull=True)
            .select_related("assignee")
            .order_by("order", "pk")
        )
        if pk:
            return milestone_json(rows.get(pk=pk))
        if request.GET.get("project_id"):
            rows = rows.filter(project_id=positive_query_int(request.GET["project_id"], "project_id"))
        return [milestone_json(m) for m in rows]
    require((request.method == "POST") == (pk is None), "无效路径", 405)
    pid = (
        Milestone.objects.values_list("project_id", flat=True).get(pk=pk)
        if pk
        else integer(data.get("project_id"), "project_id")
    )
    return write_milestone(request, data, pk, pid)


@transaction.atomic
def write_milestone(request, data, pk, pid):
    # Resolve the project before this transaction: all snapshot reads must follow its lock.
    meeting = check_meeting(data, pid)
    p = Project.objects.select_for_update().get(pk=pid)
    permit(can_manage_project(request.user, p) or (pk is None and is_live_host(meeting, request.user)))
    if pk is None:
        require(not p.group_id or p.group.kind != "events", "事件项目按事件维护方案与待办，无需新建里程碑")
    m = (
        Milestone.objects.select_for_update().get(pk=pk, deleted=False)
        if pk
        else Milestone(project=p)
    )
    if pk:
        version(m, data)
    before = milestone_json(m) if pk else None
    if request.method == "DELETE":
        require(
            not m.todos.filter(deleted=False).exists(), "请先处理里程碑下的待办", 409
        )
        audit(request.user, "delete", m, before=before)
        m.deleted = True
        save_change(m)
        from .sprints import prune_sprint_scope
        prune_sprint_scope(p, request.user, milestone_id=m.pk)
        return None, 204
    m.title = text_field(data, "title", m.title, 30, True)
    m.description = text_field(data, "description", m.description)
    if "assignee" in data:
        if request.user.effective_role != "admin" and str(data["assignee"]).casefold() == "admin":
            require(pk and m.assignee_id and m.assignee.username == "admin", "不能选择内置管理员", 403)
        m.assignee = person(data["assignee"]) if data["assignee"] else None
        require(
            not m.assignee or p.followers.filter(pk=m.assignee_id).exists(),
            "负责人须为项目跟进人",
        )
    dates(m, data)
    for day in (m.start_date, m.end_date):
        if day:
            require(not p.start_date or day >= p.start_date, f"里程碑日期不能早于项目开始日 {p.start_date}")
            require(not p.end_date or day <= p.end_date, f"里程碑日期不能晚于项目结束日 {p.end_date}")
    m.order = integer(data.get("order", m.order), "order", 0, 2**32 - 1)
    if pk:
        save_change(m)
    else:
        m.save()
    after = milestone_json(m)
    if meeting:
        after["meeting_id"] = meeting.pk
    audit(
        request.user,
        "update" if pk else "create",
        m,
        before=before,
        after=after,
    )
    return milestone_json(m), 200 if pk else 201


def queue_job(t, action, transition=None, *, create_fields=None):
    payload = {
        "title": t.title,
        "description": t.description,
        "assignee": t.assignee.username,
        "status": t.status,
        "transition": transition,
    }
    if create_fields:
        payload.update(create_fields)
    if request_id.get():
        payload["_request_id"] = request_id.get()
    job = JiraJob.objects.create(todo=t, action=action, payload=payload)
    if t.sync_state not in ("failed", "uncertain"):
        t.sync_state, t.sync_error = "queued", ""
        t.save(update_fields=["sync_state", "sync_error"])
    return job


def filter_todos(qs, user, params):
    from .work_items import date_range, dated_todos

    qs = dated_todos(qs, date_range(params))
    scope = params.get("scope", "")
    require(scope in ("", "mine", "team"), "待办范围无效")
    if scope == "mine":
        qs = qs.filter(assignee=user)
    if scope == "team":
        qs = qs.filter(Q(milestone__project__reporter=user) | Q(milestone__project__followers=user)).distinct()
        if params.get("others_only") == "1":
            qs = qs.exclude(assignee=user)
    if params.get("project_id"):
        qs = qs.filter(milestone__project_id=positive_query_int(params["project_id"], "project_id"))
    for key, field in (("status", "status"), ("priority", "priority"), ("assignee", "assignee__username")):
        if params.get(key):
            qs = qs.filter(**{field: params[key]})
    if params.get("overdue") == "1":
        qs = qs.filter(end_date__lt=timezone.localdate()).exclude(status="done")
    if params.get("blocked") == "1":
        qs = qs.exclude(block_reason="").exclude(status="done")
    if params.get("q"):
        term = params["q"]
        qs = qs.filter(Q(title__icontains=term) | Q(description__icontains=term)
                       | Q(milestone__title__icontains=term) | Q(milestone__project__name__icontains=term))
    return qs


@endpoint("GET POST PATCH DELETE")
def todos(request, data, pk=None):
    if request.method == "GET":
        qs = todos_query()
        if pk:
            return todo_json(qs.get(pk=pk))
        qs = filter_todos(qs, request.user, request.GET)
        order = Case(
            *[
                When(priority=name, then=Value(i))
                for i, name in enumerate(("urgent", "high", "medium", "low"))
            ],
            output_field=IntegerField(),
        )
        rows = qs.order_by(order, F("end_date").asc(nulls_last=True), "id")
        items = [todo_json(t) for t in rows]
        if request.GET.get("include_verification") == "1" and manager(request.user):
            pending = {t.pk: t.link_label.hex for t in rows if t.jira_gateway and not t.jira_key
                       and t.sync_state == "uncertain" and not t.milestone.deleted}
            if pending:
                projects = set(Project.objects.filter(
                    Q(reporter=request.user) | Q(followers=request.user), archived_at__isnull=True,
                    pk__in={t.milestone.project_id for t in rows if t.pk in pending},
                ).exclude(status__in=("completed", "paused")).exclude(group__kind="events")
                  .values_list("pk", flat=True))
                for row in items:
                    if row["id"] in pending and row["project_id"] in projects:
                        row["jira_request_id"] = pending[row["id"]]
        return items
    require((request.method == "POST") == (pk is None), "无效路径", 405)
    mid = (
        Todo.objects.values_list("milestone_id", flat=True).get(pk=pk, deleted=False)
        if pk
        else integer(data.get("milestone_id"), "milestone_id")
    )
    m = Milestone.objects.get(pk=mid, deleted=False)
    return write_todo(request, data, pk, m)


@transaction.atomic
def write_todo(request, data, pk, m, *, validate_only=False):
    mid = m.pk
    meeting = check_meeting(data, m.project_id)
    p = Project.objects.select_for_update().get(pk=m.project_id)
    require(
        Milestone.objects.filter(pk=mid, deleted=False).exists(), "里程碑已删除", 409
    )
    t = (
        Todo.objects.select_for_update().get(pk=pk, deleted=False)
        if pk
        else Todo(milestone=m)
    )
    live_host = is_live_host(meeting, request.user) and (not p.group_id or p.group.kind != "events")
    own_task = t.assignee_id == request.user.pk if pk else data.get("assignee") == request.user.username
    daily_access = project_manager(request.user, p) or (own_task and p.followers.filter(pk=request.user.pk).exists())
    permit(daily_access or (live_host and request.method != "DELETE"))
    if pk is None:
        require(not p.group_id or p.group.kind != "events", "请在事件的短期或长期方案下添加待办")
    before = todo_json(t) if pk else None
    linked = t.sync_state != "unlinked"
    if pk:
        version(t, data)
        if request.method == "DELETE" and linked and not t.jira_key:
            permit(can_manage_jira(request.user, t, p))
            existing = JiraJob.objects.select_for_update().filter(todo=t).exclude(state="done").order_by("pk")
            first = existing.first()
            require(t.sync_state == "failed" and first and first.action == "create" and
                    first.state == "failed" and not first.verify_only,
                    "Jira 建单结果尚未确认，请先核对后再删除", 409)
            # Later SDK edits cannot run ahead of the failed create. Retain their history.
            existing.filter(state="queued").update(state="cancelled", detail="本地待办已删除", updated_at=timezone.now())
            linked = False
        require(
            not JiraJob.objects.filter(todo=t, action="delete")
            .exclude(state__in=("done", "cancelled"))
            .exists(),
            "该待办正在同步删除",
            409,
        )
    if request.method == "DELETE":
        if linked:
            permit(can_manage_jira(request.user, t, p))
        require(not (t.jira_gateway and t.jira_key), "生产 Jira 尚未接入联动删除，已保留此待办和工单", 409)
        if linked:
            queue_job(t, "delete")
        else:
            t.deleted = True
        save_change(t)
        if not linked:
            from .sprints import prune_sprint_scope
            prune_sprint_scope(p, request.user, todo_id=t.pk)
        audit(
            request.user,
            "delete_requested" if linked else "delete",
            t,
            before=before,
            result="pending" if linked else "success",
        )
        return (todo_json(t), 202) if linked else (None, 204)
    if "milestone_id" in data and data["milestone_id"] != mid:
        target = Milestone.objects.get(
            pk=integer(data["milestone_id"], "milestone_id"), deleted=False
        )
        require(target.project_id == p.pk, "待办只能在同一项目的里程碑间移动")
        t.milestone = target
    sync_sdk = linked and not t.jira_gateway and daily_access and can_manage_jira(request.user, t, p)
    t.title = text_field(data, "title", t.title, 60, True)
    t.description = text_field(data, "description", t.description)
    from .models import WORK_FIELDS

    if any(key in data for key in WORK_FIELDS):
        notes = {key: text_field(data, key, (t.work_notes or {}).get(key, "")) for key in WORK_FIELDS}
        t.work_notes = {key: value for key, value in notes.items() if value} or None
    t.block_reason = text_field(data, "block_reason", t.block_reason, 200)
    t.priority = choice(
        data, "priority", t.priority, ("urgent", "high", "medium", "low")
    )
    if request.user.effective_role != "admin" and str(data.get("assignee", "")).casefold() == "admin":
        require(pk and t.assignee.username == "admin", "不能选择内置管理员", 403)
    owner = (
        person(data["assignee"])
        if "assignee" in data and not (pk and data["assignee"] == before["assignee"])
        else (Person.objects.select_for_update().get(pk=t.assignee_id) if t.assignee_id else None)
    )
    require(owner and p.followers.filter(pk=owner.pk).exists(), "请选择本项目跟进人")
    status = choice(data, "status", t.status, ("open", "doing", "done"))
    require(status == "done" or owner.is_active, "负责人已停用，请选择在用的项目跟进人")
    previous = t.status
    if status != previous and (status == "done" or previous == "done"):
        permit(pk and (manager(request.user) or live_host or request.user.pk == t.assignee_id))
        require(previous != "done" or not p.group_id or p.group.kind != "events",
                "此项目已转为事件项目，请在对应事件下新建整改待办", 409)
        require(previous != "done" or status == "open", "取消完成后回到未开始")
        t.completed_at = timezone.now() if status == "done" else None
    t.assignee, t.status = owner, status
    dates(t, data)
    if validate_only:
        return
    if (
        meeting and meeting.status in ("locked", "live") and previous != status and status == "done"
        and not meeting.agenda[0].get("locked_at")
    ):
        # 旧会议无锁定记录时，从本场首次确认完成起保留。check_meeting 已锁住会议行。
        locked_at = stamp(agenda_locked_at(meeting) or t.completed_at)
        for row in meeting.agenda:
            row["locked_at"] = locked_at
        meeting.save(update_fields=["agenda"])
    if pk:
        save_change(t)
    else:
        t.save()
    if sync_sdk:
        transition = status if previous != status and "done" in (status, previous) else None
        if transition or before["title"] != t.title or before["description"] != t.description:
            queue_job(t, "update", transition)
    after = todo_json(t)
    if meeting:
        after["meeting_id"] = meeting.pk
    audit(request.user, "update" if pk else "create", t, before=before, after=after)
    return todo_json(t), 200 if pk else 201
