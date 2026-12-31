from collections import defaultdict

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .events import event_json
from .http import audit, boolean, choice, date_field, endpoint, local_date_bounds, manager, permit, person, require, stamp, text_field, version
from .jira_create_api import READBACK_FAILED, create_url_configured, direct_configured, gateway_enabled
from .models import EventRemediation, Incident, Person, Project, ProjectEvent, RemediationDay, RemediationJira, RemediationTask
from .projects import project_manager


def events_query():
    return ProjectEvent.objects.filter(project__deleted_at__isnull=True, project__group__kind="events").select_related(
        "incident__remediation__owner", "private_remediation__owner", "recorder"
    )


def visible_tasks():
    # A collected incident can still be actionable via a different, undeleted project.
    links = events_query().order_by()
    return RemediationTask.objects.filter(
        Q(remediation__manual_event_id__in=links.values("pk"))
        | Q(remediation__incident_id__in=links.filter(incident_id__isnull=False).values("incident_id"))
    )


def assignee(user, name, previous_id):
    target = person(name)
    require(user.effective_role == "admin" or target.username != "admin" or target.pk == previous_id,
            "不能选择内置管理员", 403)
    return target


def case_of(event):
    if event.incident_id:
        return getattr(event.incident, "remediation", None)
    return getattr(event, "private_remediation", None)


def owner_of(event, case):
    if case:
        return case.owner
    # Older manual records used their recorder as the effective owner.
    if not event.incident_id:
        return event.recorder or event.project.reporter
    first_link = ProjectEvent.objects.filter(incident_id=event.incident_id).select_related(
        "project__reporter"
    ).order_by("pk").first()
    return first_link.project.reporter


def identity(user):
    return (user.username, user.first_name or user.username) if user else ("", "")


def is_recovered(event, case):
    # Collection establishes recovery, but does not provide a recovery timestamp.
    return bool(event.incident_id or (case and case.recovered_at))


def state(event, case):
    username, name = identity(owner_of(event, case))
    archived_at = stamp(case.archived_at) if (case and case.archived_at) else None
    return {
        "version": case.version if case else 0, "owner": username, "owner_name": name,
        "short_plan": case.short_plan if case else "", "long_plan": case.long_plan if case else "",
        "recovered": is_recovered(event, case), "recovered_at": stamp(case.recovered_at) if case else None,
        "archived_at": archived_at,
        "event_status": "archived" if archived_at else "active",
    }


def can_manage(user, event, case):
    owner = owner_of(event, case)
    return bool(owner and owner.pk == user.pk) or project_manager(user, event.project)


def task_json(task):
    username, name = identity(task.assignee)
    return {"id": task.pk, "version": task.version, "plan": task.plan, "title": task.title,
            "assignee": username, "assignee_name": name, "priority": task.priority, "due_date": stamp(task.due_date),
            "block_reason": task.block_reason, "done": task.done}


def task_view(user, task, manage, event):
    job = getattr(task, "jira", None)
    allowed = manage or user.pk == task.assignee_id
    return {**task_json(task), "system": event.system, "can_toggle": allowed, "can_create_jira": allowed,
            "jira_key": job.jira_key if job else None, "jira_status": job.jira_status if job else "",
            "jira_gateway": job.jira_gateway if job else gateway_enabled(),
            "jira_assignee_account": job.jira_assignee_account if job else "",
            "jira_assignee_name": job.jira_assignee_name if job else "",
            "start_date": job.payload.get("start_date") if job else None,
            "end_date": job.payload.get("end_date") if job else stamp(task.due_date),
            "sync_state": job.state if job else "unlinked", "sync_error": job.detail if job else ""}


def meeting_task_json(task):
    row = task_json(task)
    job = getattr(task, "jira", None)
    if job and job.jira_key:
        # Meeting snapshots need the linked status, not the request or account details.
        row.update(jira_key=job.jira_key, jira_status=job.jira_status, sync_state=job.state,
                   sync_error=READBACK_FAILED if job.detail == READBACK_FAILED else "")
    return row


def source_and_case(project_id, pk, *, write):
    # Same project -> incident lock order as the collector. Two project links may share one case.
    if write:
        Project.objects.select_for_update().get(pk=project_id, group__kind="events")
    event = events_query().select_related("project").get(project_id=project_id, pk=pk)
    if not write:
        return event, case_of(event)
    if event.incident_id:
        # The shared source may have been refreshed through another project while waiting.
        event.incident = Incident.objects.select_for_update().get(pk=event.incident_id)
        key = {"incident_id": event.incident_id}
    else:
        key = {"manual_event_id": pk}
    case = EventRemediation.objects.select_for_update().filter(**key).first()
    return event, case


def new_case(event):
    return EventRemediation(incident_id=event.incident_id,
                            manual_event_id=None if event.incident_id else event.pk,
                            owner=owner_of(event, None))


def changed(case):
    RemediationDay.objects.get_or_create(remediation=case, day=timezone.localdate())


def task_counts(cases):
    return {row["remediation_id"]: row for row in RemediationTask.objects.filter(remediation_id__in=cases)
            .values("remediation_id").annotate(
                total=Count("pk"),
                completed=Count("pk", filter=Q(done=True)),
                overdue=Count("pk", filter=Q(done=False, due_date__lt=timezone.localdate())),
                short_total=Count("pk", filter=Q(plan="short")),
                short_done=Count("pk", filter=Q(plan="short", done=True)),
                long_total=Count("pk", filter=Q(plan="long")),
                long_done=Count("pk", filter=Q(plan="long", done=True)),
            )}


@endpoint("GET")
def remediation_list(request, data, project_id):
    Project.objects.get(pk=project_id, group__kind="events")
    events = list(events_query().filter(project_id=project_id).order_by("-occurred_at", "-pk"))
    counts = task_counts([c.pk for e in events if (c := case_of(e))])
    links = dict(events_query().filter(incident_id__in=[e.incident_id for e in events if e.incident_id])
                 .order_by().values_list("incident_id").annotate(n=Count("pk")))
    result = []
    for event in events:
        case = case_of(event)
        username, name = identity(owner_of(event, case))
        stats = counts.get(case.pk if case else None, {})
        qr = case.quality_review if (case and isinstance(case.quality_review, dict)) else {}
        result.append({
            **event_json(event), "owner": username, "owner_name": name,
            "recovered": is_recovered(event, case), "recovered_at": stamp(case.recovered_at) if case else None,
            "total": stats.get("total", 0), "done": stats.get("completed", 0),
            "overdue": stats.get("overdue", 0),
            "short_total": stats.get("short_total", 0), "short_done": stats.get("short_done", 0),
            "long_total": stats.get("long_total", 0), "long_done": stats.get("long_done", 0),
            "project_count": links.get(event.incident_id, 1),
            "report_stage": (case.report_stage if case and case.report_stage else "draft"),
            "quality_status": qr.get("status", "pending"),
            "quality_passed": bool(qr.get("passed", False)),
            "report_published_at": stamp(case.report_published_at) if (case and case.report_published_at) else None,
            "archived_at": stamp(case.archived_at) if (case and case.archived_at) else None,
            "event_status": "archived" if (case and case.archived_at) else "active",
        })
    return result


def _task_sort_key(task):
    return (0 if task.plan == "short" else 1, task.pk)


def detail_json(user, event, case):
    from .incident_report import normalized_report

    manage = can_manage(user, event, case)
    links = events_query().filter(incident_id=event.incident_id) if event.incident_id else events_query().filter(pk=event.pk)
    projects = [{"id": pid, "name": name, "event_id": eid} for pid, name, eid in
                links.order_by("project_id").values_list("project_id", "project__name", "pk")]
    from .work_items import remediation_times

    rows = sorted(
        case.tasks.select_related("assignee", "jira").order_by("pk"),
        key=_task_sort_key,
    ) if case else []
    created, completed = remediation_times([task.pk for task in rows])
    gateway = gateway_enabled()
    return {
        **state(event, case),
        "event": event_json(event),
        "jira_gateway": gateway,
        "jira_create_configured": create_url_configured() if gateway else direct_configured(),
        "projects": projects,
        "can_manage": manage,
        "can_group_review": manager(user),
        "report_stage": (case.report_stage if case and case.report_stage else "draft"),
        "report_data": normalized_report(event, case, tasks=rows),
        "quality_review": (case.quality_review if (case and isinstance(case.quality_review, dict)) else {}),
        "sre_group_review": (case.sre_group_review if (case and isinstance(case.sre_group_review, dict)) else {}),
        "report_published_at": stamp(case.report_published_at) if (case and case.report_published_at) else None,
        "tasks": [{**task_view(user, t, manage, event), "created_at": created.get(t.pk),
                   "completed_at": completed.get(t.pk)} for t in rows],
    }


@endpoint("GET PATCH")
@transaction.atomic
def detail(request, data, project_id, pk):
    write = request.method == "PATCH"
    event, case = source_and_case(project_id, pk, write=write)
    if write:
        permit(can_manage(request.user, event, case))
        require(data.keys() <= {"version", "owner", "recovered", "archived", "short_plan", "long_plan"}, "存在不支持的整改字段")
        before = state(event, case)
        require(type(data.get("version")) is int and data["version"] == before["version"], "整改信息已更新，请刷新核对后再提交", 409)
        case = case or new_case(event)
        if "owner" in data:
            case.owner = assignee(request.user, data["owner"], case.owner_id)
        if "recovered" in data:
            recovered = boolean(data["recovered"], "recovered")
            if event.incident_id:
                require(recovered, "采集事件的业务已恢复，无需修改")
            elif recovered != bool(case.recovered_at):
                case.recovered_at = timezone.now() if recovered else None
        if "archived" in data:
            archived = boolean(data["archived"], "archived")
            if archived != bool(case.archived_at):
                case.archived_at = timezone.now() if archived else None
        incoming = {key: text_field(data, key, before[key], 4000) for key in ("short_plan", "long_plan")}
        edits = {key: value for key, value in incoming.items() if value != before[key]}
        if edits and case.report_data:
            from .incident_report import invalidate_review, normalized_report, revise_plan_text

            # Resolve deleted tasks and asynchronously assigned Jira keys before
            # matching by text, using the same plan the report editor sees.
            case.report_data = normalized_report(event, case)
            for key, value in edits.items():
                revise_plan_text(case.report_data, key, value)
            invalidate_review(case)
        for key, value in edits.items():
            setattr(case, key, value)
        after = state(event, case)
        changed_fields = [k for k in ("owner", "recovered_at", "archived_at", "short_plan", "long_plan") if after[k] != before[k]]
        if changed_fields:
            case.version = before["version"] + 1
            case.save()
            changed(case)
            after["version"] = case.version
            if event.incident_id:
                # The recovery fields are only for compatibility with older API clients.
                for record in (before, after):
                    record.pop("recovered", None)
                    record.pop("recovered_at", None)
            action_name = "update"
            if changed_fields == ["archived_at"]:
                action_name = "archive" if case.archived_at else "unarchive"
            audit(request.user, action_name, case, before={**before, "project_id": project_id},
                  after={**after, "project_id": project_id})
        elif not case.pk:
            case = None
    return detail_json(request.user, event, case)


@endpoint("POST PATCH DELETE")
def tasks(request, data, project_id, pk, task_id=None):
    return write_task(request, data, project_id, pk, task_id)


def write_task(request, data, project_id, pk, task_id=None):
    # Discover shared links before the transaction so snapshot reads follow the project locks.
    project_ids = set()
    if request.method == "DELETE" or (request.method == "PATCH" and "plan" in data):
        project_ids.add(project_id)
        incident_id = ProjectEvent.objects.filter(pk=pk, project_id=project_id).values_list("incident_id", flat=True).first()
        if incident_id:
            project_ids.update(ProjectEvent.objects.filter(incident_id=incident_id).values_list("project_id", flat=True))
    return _write_task(request, data, project_id, pk, task_id, project_ids)


def _prune_task_sprints(actor, projects, event, case, old_plan, *, deleted_id=None):
    from .sprints import prune_sprint_scope

    links = {event.project_id: event.pk}
    if case.incident_id:
        links = dict(ProjectEvent.objects.select_for_update().filter(
            incident_id=case.incident_id
        ).values_list("project_id", "pk"))
        require(set(links) == {p.pk for p in projects}, "项目关联事件已变化，请刷新后重试", 409)
    # A phase is selectable only while it has tasks. Keep explicit task IDs on a phase move.
    empty = not case.tasks.select_for_update().filter(plan=old_plan).exists()
    for project in projects:
        phase = {"event_id": links[project.pk], "plan": old_plan} if empty else None
        prune_sprint_scope(project, actor, task_id=deleted_id, empty_plan=phase)


@transaction.atomic
def _write_task(request, data, project_id, pk, task_id, project_ids):
    create = request.method == "POST"
    require(create == (task_id is None), "无效路径", 405)
    require(task_id is None or task_id <= 2**63 - 1, "待办不存在", 404)
    if project_ids:
        # All affected projects in primary-key order, then incident -> case -> task.
        locked_projects = list(Project.all_objects.select_for_update().filter(pk__in=project_ids).order_by("pk"))
    event, case = source_and_case(project_id, pk, write=True)
    manage = can_manage(request.user, event, case)
    if create:
        permit(manage)
        if case is None:
            case = new_case(event)
            case.save()
        elif case.version == 0:
            # The first task starts human remediation, as did creating the case lazily.
            case.version = 1
            case.save(update_fields=["version"])
        task = RemediationTask(remediation=case)
        before = None
    else:
        require(case is not None, "待办不存在", 404)
        task = case.tasks.select_for_update().get(pk=task_id)
        permit(manage or (request.method == "PATCH" and request.user.pk == task.assignee_id
                          and data.keys() == {"version", "done"}))
        version(task, data)
        before = task_json(task)
    if request.method == "DELETE":
        # See submissions committed through another project after our initial snapshot.
        job = RemediationJira.objects.select_for_update().filter(task=task).first()
        if job:
            require(job.state == "failed" and not job.jira_key and not job.verify_only,
                    "待办已提交 Jira，不能删除", 409)
            job.delete()
        audit(request.user, "delete", task, before={**before, "remediation_id": case.pk, "project_id": project_id})
        task.delete()
        _prune_task_sprints(request.user, locked_projects, event, case, before["plan"], deleted_id=task_id)
        unbound = False
        for field in ("short_plan_items", "long_plan_items"):
            for row in (case.report_data or {}).get(field, []):
                if row.get("task_id") == task_id:
                    for key in ("task_id", "sync_state", "jira_status"):
                        row.pop(key, None)
                    unbound = True
        if unbound:
            case.version += 1
            case.save(update_fields=["report_data", "version"])
        changed(case)
        return None, 204
    require(data.keys() <= {"version", "plan", "title", "assignee", "priority", "due_date", "block_reason", "done"},
            "存在不支持的待办字段")
    task.plan = choice(data, "plan", task.plan, ("short", "long"))
    task.title = text_field(data, "title", task.title, 200, True)
    changing_assignee = create or ("assignee" in data and data["assignee"] != before["assignee"])
    if changing_assignee:
        task.assignee = assignee(request.user, data.get("assignee"), task.assignee_id)
    task.priority = choice(data, "priority", task.priority, ("urgent", "high", "medium", "low"))
    if "due_date" in data:
        task.due_date = date_field(data["due_date"])
    task.block_reason = text_field(data, "block_reason", task.block_reason, 200)
    if "done" in data:
        task.done = boolean(data["done"], "done")
    if not changing_assignee and before["done"] and not task.done:
        require(Person.objects.select_for_update().filter(pk=task.assignee_id, is_active=True).exclude(
            role="pending").exists(), "跟进人已停用，请先转交整改待办", 409)
    if create or task_json(task) != before:
        if not create:
            task.version += 1
        task.save()
        if not create and task.plan != before["plan"]:
            _prune_task_sprints(request.user, locked_projects, event, case, before["plan"])
        changed(case)
        context = {"remediation_id": case.pk, "project_id": project_id}
        audit(request.user, "create" if create else "update", task, before={**before, **context} if before else None,
              after={**task_json(task), **context})
    return task_view(request.user, task, manage, event), 201 if create else 200


def meeting_event_query(project_ids, start, end):
    """Shared by the agenda and the lightweight workbench report check."""
    begin, until = local_date_bounds(start, end)
    active_cases = RemediationDay.objects.filter(day__range=(start, end)).values("remediation_id")
    today = timezone.localdate()
    overdue_cases = RemediationTask.objects.filter(done=False, due_date__lt=today, due_date__lte=end).values("remediation_id")
    match = Q(occurred_at__gte=begin, occurred_at__lt=until)
    for cases in (active_cases, overdue_cases):
        match |= Q(incident__remediation__in=cases) | Q(private_remediation__in=cases)
    return events_query().filter(project_id__in=project_ids).filter(match).filter(
        Q(occurred_at__lt=until) | Q(occurred_at__isnull=True)
    ).filter(
        (Q(incident__isnull=True) | Q(incident__remediation__isnull=True) | Q(incident__remediation__archived_at__isnull=True))
        & (Q(private_remediation__isnull=True) | Q(private_remediation__archived_at__isnull=True))
    )


def meeting_events(project_ids, start, end, selected_events=None):
    result = defaultdict(list)
    if not project_ids:
        return result
    # A deleted pin still means "only these events". The pinned query below
    # already omits missing rows. Never widen an empty result to the full period.
    selected_map = selected_events or {}
    begin, until = local_date_bounds(start, end)
    active_cases = RemediationDay.objects.filter(day__range=(start, end)).values("remediation_id")
    today = timezone.localdate()
    auto_pids = [pid for pid in project_ids if pid not in selected_map]
    events = []
    if auto_pids:
        events.extend(meeting_event_query(auto_pids, start, end).order_by("-occurred_at", "pk"))
    pinned_q = Q()
    for pid in project_ids:
        if pid in selected_map:
            pinned_q |= Q(project_id=pid, pk__in=selected_map[pid])
    if pinned_q:
        events.extend(events_query().filter(pinned_q).order_by("-occurred_at", "pk"))
    ids = {c.pk for e in events if (c := case_of(e))}
    changed_ids = set(active_cases.filter(remediation_id__in=ids).values_list("remediation_id", flat=True))
    by_case = defaultdict(list)
    for t in RemediationTask.objects.filter(remediation_id__in=ids).select_related("assignee", "jira").order_by("pk"):
        by_case[t.remediation_id].append(t)
    for cid in by_case:
        by_case[cid].sort(key=_task_sort_key)
    for event in events:
        case = case_of(event)
        tasks = by_case.get(case.pk, []) if case else []
        overdue = sum(1 for t in tasks if not t.done and t.due_date and t.due_date < today and t.due_date <= end)
        reasons = []
        if event.occurred_at and begin <= event.occurred_at < until:
            reasons.append("本期发生")
        if case and case.pk in changed_ids:
            reasons.append("本期整改进展")
        if overdue:
            reasons.append("仍有逾期待办")
        if event.project_id in selected_map and event.pk in selected_map[event.project_id]:
            reasons.insert(0, "会议指定事件")
        if reasons:
            result[event.project_id].append({
                **event_json(event), **{k: v for k, v in state(event, case).items()
                                       if k not in ("version", "recovered", "recovered_at")},
                "reasons": reasons, "total": len(tasks), "done": sum(t.done for t in tasks), "overdue": overdue,
                "tasks": [{**meeting_task_json(t), "system": event.system} for t in tasks],
            })
    return result
