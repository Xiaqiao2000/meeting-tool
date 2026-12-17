"""Build a quarter from dated source facts, including the dated links of shared incidents."""

import calendar
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from .http import local_date_bounds, require
from .models import Todo, WorkHistory
from .writing_layout import Heading, delivery_line, group_text, item_line, period_heading, risk_text


class WorkPeriod:
    def __init__(self, start, end):
        now = timezone.now()
        today = timezone.localdate(now)
        require(start and end and start <= end, "请选择有效起止日期")
        self.start, self.end = start, end
        self.as_of = min(today, end)
        self.ended = end < today
        self.begin, self.until = local_date_bounds(start, end)
        if not self.ended:
            self.until = now + timedelta(microseconds=1)


class Period(WorkPeriod):
    def __init__(self, year, quarter):
        today = timezone.localdate()
        require(1000 <= year <= today.year and 1 <= quarter <= 4, "请选择有效的年份和季度")
        start = date(year, 3 * quarter - 2, 1)
        require(start <= today, "该季度尚未开始")
        next_quarter = date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)
        super().__init__(start, next_quarter - timedelta(days=1))


def active_fact(timeline, when):
    for fact in reversed(timeline):
        if fact.at <= when:
            return None if fact.snapshot.get("deleted") else fact
    return None


def latest_tasks(rows, begin=None):
    """A second save of a completed item cannot reassign the completed work."""
    result = {}
    for row in rows.order_by("at", "pk").iterator(chunk_size=500):
        key = row.kind, row.record_id
        prior = result.get(key)
        if begin is not None:
            row.created = prior.created if prior else (
                None if row.snapshot.get("baseline") or row.snapshot.get("creation_unknown") else row.at
            )
            if row.snapshot.get("created"):
                row.created = datetime.fromisoformat(row.snapshot["created"])
            row.reopened = bool(prior and (prior.reopened or (
                prior.snapshot.get("done") and prior.at < begin <= row.at and not row.snapshot.get("done")
            )))
        if row.snapshot.get("deleted"):
            result.pop(key, None)
        elif prior and prior.snapshot.get("done") and row.snapshot.get("done"):
            # An explicit outcome can be recorded after completing the work.
            # Preserve the original owner, classification, due date and delivery instant.
            if "work" in row.snapshot and prior.person_id == row.person_id:
                prior.snapshot["work"] = row.snapshot["work"]
            continue
        else:
            result[key] = row
    return result.values()


def select_tasks(facts, project_id, person_id, event_sources, begin):
    ordinary = facts.filter(kind="todo")
    fixes = facts.filter(kind="fix")
    notes = facts.filter(kind="note")
    if project_id:
        ordinary = ordinary.filter(project_id=project_id)
        # Older audits sometimes identify the originating project even if the event was deleted.
        source_match = Q(snapshot__origin=project_id)
        if event_sources:
            source_match |= Q(snapshot__source__in=list(event_sources))
        fixes = fixes.filter(record_id__in=fixes.filter(source_match).values("record_id"))
        notes = notes.filter(project_id=project_id)
    elif person_id:
        # Filter candidates first, then replay ALL transitions, including a transfer away or a deletion.
        ordinary = ordinary.filter(record_id__in=ordinary.filter(person_id=person_id).values("record_id"))
        fixes = fixes.filter(record_id__in=fixes.filter(person_id=person_id).values("record_id"))
        notes = notes.filter(person_id=person_id)
    return latest_tasks(ordinary | fixes | notes, begin)


def project_refs(row, projects, events, project_id, cutoff):
    data = row.snapshot
    when = row.at if data.get("done") else cutoff
    source = data.get("source")
    incident = ""
    ids = set()
    if row.kind == "fix":
        for timeline in events.get(source, {}).values():
            link = active_fact(timeline, when)
            if link:
                ids.add(link.project_id)
                incident = link.snapshot["title"]
        if data.get("origin"):
            ids.add(data["origin"])
    else:
        ids.add(row.project_id)
    refs = []
    for pid in sorted(ids):
        if project_id and pid != project_id:
            continue
        timeline = projects.get(pid, [])
        project = active_fact(timeline, when)
        if not project and timeline and timeline[0].at <= when:
            # The project was removed at completion and restored before the cutoff.
            continue
        if timeline and timeline[0].at <= cutoff and not active_fact(timeline, cutoff):
            continue
        if row.kind == "fix" and project and project.snapshot.get("kind") == "standard":
            continue
        refs.append({"id": pid, "name": project.snapshot["name"] if project else f"项目 #{pid}"})
    return refs, incident


@dataclass
class ProjectProgress:
    name: str
    total: int = 0
    done: int = 0
    involved: int = 0
    completed: int = 0
    blocked: int = 0
    late: int = 0
    stages: dict = field(default_factory=lambda: defaultdict(Counter))


def _future(data, period):
    return bool(data.get("start") and data["start"] > period.as_of.isoformat() and data.get("state") != "doing")


def _project_progress(period, ids, projects, events, selected, cutoff, stages=None):
    """Count once per project at the same cutoff as the period evidence, including prior deliveries."""
    result = {}
    for pid in ids:
        current = active_fact(projects.get(pid, []), cutoff)
        if current:
            result[pid] = ProjectProgress(current.snapshot["name"])
    for row in selected:
        data = row.snapshot
        done = bool(data.get("done"))
        if row.kind == "note" or (row.kind == "fix" and not done and data.get("unverified_source")):
            continue
        refs, _ = project_refs(row, projects, events, None, cutoff)
        for ref in refs:
            pid = ref["id"]
            if pid not in ids:
                continue
            stats = result.setdefault(pid, ProjectProgress(ref["name"]))
            stats.total += 1
            stats.done += int(done)
            if done and (row.at < period.begin or data.get("unknown_completion")):
                continue
            if not done and _future(data, period):
                continue
            stats.involved += 1
            stats.completed += int(done)
            late = bool(data.get("due") and data["due"] < period.as_of.isoformat())
            if not done:
                stats.blocked += int(bool(data.get("block")))
                stats.late += int(late)
            if stages is not None:
                phase = active_fact(stages.get(data.get("milestone"), []), row.at if done else cutoff)
                if phase or row.kind == "fix":
                    label = phase.snapshot["title"] if phase else "短期整改" if data.get("plan") == "short" else "长期整改"
                    counts = stats.stages[label]
                    counts["done" if done else "open"] += 1
                    counts["blocked"] += int(not done and bool(data.get("block")))
                    counts["late"] += int(not done and late)
    return result


def personal_project_progress(period, ids):
    """Only aggregate the projects touched by this person. No peer prose leaves this function."""
    if not ids:
        return {}
    facts = WorkHistory.objects.filter(at__lt=period.until)
    projects = defaultdict(list)
    events = defaultdict(lambda: defaultdict(list))
    stages = defaultdict(list)
    context = facts.filter(project_id__in=ids, kind__in=("project", "event", "milestone"))
    for fact in context.order_by("at", "pk").iterator(chunk_size=500):
        if fact.kind == "project":
            projects[fact.project_id].append(fact)
        elif fact.kind == "milestone":
            stages[fact.record_id].append(fact)
        else:
            events[fact.snapshot["source"]][fact.record_id].append(fact)
    candidates = Q(kind="todo", project_id__in=ids)
    fixes = facts.filter(kind="fix").filter(Q(snapshot__source__in=list(events)) | Q(snapshot__origin__in=list(ids)))
    candidates |= Q(kind="fix", record_id__in=fixes.values("record_id"))
    return _project_progress(period, ids, projects, events, latest_tasks(facts.filter(candidates)),
                             period.until - timedelta(microseconds=1), stages)


def quarterly_rows(period, *, project_id=None, person_id=None, upcoming=None, progress=None):
    facts = WorkHistory.objects.filter(at__lt=period.until)
    # Personal summaries used to materialize every milestone and every project
    # on the site. Resolve candidate tasks first, without losing transfer history.
    event_sources = set()
    context = facts.filter(kind__in=["project", "event", "milestone"])
    if project_id:
        context = context.filter(project_id=project_id)
        event_sources = {item["source"] for item in context.filter(kind="event").values_list("snapshot", flat=True)}
    selected = list(select_tasks(facts, project_id, person_id, event_sources, period.begin))
    if person_id:
        selected = [row for row in selected if row.person_id == person_id]
        ids = {r.project_id or r.snapshot.get("origin") for r in selected}
        mids = {r.snapshot.get("milestone") for r in selected}
        sources = {r.snapshot.get("source") for r in selected if r.kind == "fix"}
        relations = Q(kind="project", project_id__in=list(ids - {None}))
        relations |= Q(kind="milestone", record_id__in=list(mids - {None}))
        if upcoming is not None:
            # Replay transfers and deletions even when the person was previously
            # responsible for a future milestone that has no tasks yet.
            owned = facts.filter(kind="milestone", person_id=person_id,
                                 snapshot__start__gt=period.as_of.isoformat())
            relations |= Q(kind="milestone", record_id__in=owned.values("record_id"))
            relations |= Q(kind="project", project_id__in=owned.values("project_id"))
        if sources:
            linked = facts.filter(kind="event", snapshot__source__in=list(sources))
            relations |= Q(kind="event", snapshot__source__in=list(sources))
            relations |= Q(kind="project", project_id__in=linked.values("project_id"))
        context = context.filter(relations)
    # Creation is immutable. Never use the current due date, owner or status
    # to reconstruct a past period.
    legacy_ids = [r.record_id for r in selected if r.kind == "todo" and "created" not in r.snapshot]
    creation = dict(Todo.objects.filter(pk__in=legacy_ids).values_list("pk", "created_at"))
    projects = defaultdict(list)
    events = defaultdict(lambda: defaultdict(list))
    milestones = defaultdict(list)
    for fact in context.order_by("at", "pk").iterator(chunk_size=500):
        if fact.kind == "project":
            projects[fact.project_id].append(fact)
        elif fact.kind == "milestone":
            milestones[fact.record_id].append(fact)
        else:
            events[fact.snapshot["source"]][fact.record_id].append(fact)

    cutoff = period.until - timedelta(microseconds=1)
    project = active_fact(projects.get(project_id, []), cutoff)
    if upcoming is not None:
        for timeline in milestones.values():
            stage = active_fact(timeline, cutoff)
            if not stage or (person_id and stage.person_id != person_id):
                continue
            start = stage.snapshot.get("start")
            parent = active_fact(projects.get(stage.project_id, []), cutoff)
            if (not start or start <= period.as_of.isoformat() or not parent
                    or parent.snapshot.get("status") == "completed" or parent.snapshot.get("archived")):
                continue
            upcoming.append({
                "id": stage.record_id, "title": stage.snapshot["title"], "start": start,
                "end": stage.snapshot.get("end"), "project_id": stage.project_id, "name": parent.snapshot["name"],
            })
        upcoming.sort(key=lambda item: (item["start"], item["id"]))
    records = []
    warnings = []
    limited = WorkHistory.objects.filter(kind="coverage", at__gt=period.begin).exists()
    if limited:
        warnings.append("所选周期部分记录早于完整变更记录，已按可核实的审计和时间统计，缺少依据的完成或关联未计入。")
    for row in selected:
        data = row.snapshot
        done = data.get("done", False)
        created = creation.get(row.record_id, row.created) if row.kind == "todo" else row.created
        if row.kind == "fix" and not done and data.get("unverified_source"):
            continue
        if done and (row.at < period.begin or data.get("unknown_completion")):
            continue
        record_day = timezone.localdate(row.at)
        if row.kind == "note":
            if not data.get("created"):
                continue
            recorded = datetime.fromisoformat(data["created"])
            if not period.begin <= recorded < period.until:
                continue
            record_day = timezone.localdate(recorded)
        refs, incident = project_refs(row, projects, events, project_id, cutoff)
        if not refs:
            continue
        milestone = active_fact(milestones.get(data.get("milestone"), []), row.at if done else cutoff)
        title = milestone.snapshot["title"] if milestone else ""
        due = data.get("due")
        reference_day = record_day if done else period.as_of
        late = bool(due and due < reference_day.isoformat())
        source = {"todo": "普通待办", "fix": "短期整改" if data.get("plan") == "short" else "长期整改",
                  "note": "项目经验"}[row.kind]
        kind = "note" if row.kind == "note" else ("task" if row.kind == "todo" else "fix") if done else "open"
        start = data.get("start")
        if kind == "open" and _future(data, period):
            kind = "future"
        status = "已发布" if kind == "note" else "已完成" if done else "已逾期" if late else "未完成"
        if kind == "future":
            status = "已排期"
        elif kind == "open" and not late and data.get("state") == "doing":
            status = "进行中"
        details = []
        if title:
            details.append("里程碑 · " + title)
        if late:
            days = (reference_day - date.fromisoformat(due)).days
            details.append(f"延期 {days} 天完成" if done else f"逾期 {days} 天")
        if data.get("block") and not done:
            details.append("阻塞原因 · " + data["block"])
        unverified = bool(data.get("baseline") and not done)
        work = data.get("work", {})
        for field, label in (("progress", "进展"), ("outcome", "成果"), ("impact", "效果"), ("next_steps", "后续")):
            if work.get(field):
                details.append(label + " · " + work[field])
        records.append({
            "milestone_id": data.get("milestone"), "start_date": start, "work": work, "reopened": row.reopened,
            "created_date": timezone.localdate(created).isoformat() if created else "",
            "id": f"{row.kind}-{row.record_id}", "title": data["title"], "kind": kind, "source": source,
            "day": "" if unverified else record_day.isoformat(), "time_unverified": unverified,
            "due_date": due, "late": late, "status": status,
            "assignee": data["owner"], "projects": refs, "incident": incident, "detail": "；".join(details),
            "event_key": data.get("source"), "person_id": row.person_id, "milestone": title,
            "block": data.get("block", ""),
        })
    records.sort(key=lambda row: (row["day"], row["id"]), reverse=True)
    if progress is not None:
        ids = {p["id"] for row in records for p in row["projects"]}
        ids.update(stage["project_id"] for stage in upcoming or [])
        if person_id:
            progress.update(personal_project_progress(period, ids))
        else:
            if project_id:
                ids.add(project_id)
            else:
                for pid, timeline in projects.items():
                    current = active_fact(timeline, cutoff)
                    if current and current.snapshot.get("status") == "active" and not current.snapshot.get("archived"):
                        ids.add(pid)
            progress.update(_project_progress(period, ids, projects, events, selected, cutoff))
    return records, warnings, project.snapshot if project else {}


def work_counts(rows, period):
    tasks = [r for r in rows if r["kind"] not in ("note", "future")]
    pending = [r for r in tasks if r["kind"] == "open"]
    start = period.start.isoformat()
    return {
        "involved": len(tasks),
        "created": sum(r["created_date"] >= start for r in tasks),
        "carry": sum(bool(r["created_date"]) and r["created_date"] < start and not r["reopened"] for r in tasks),
        "reopened": sum(r["reopened"] for r in tasks),
        "unverified": sum(not r["created_date"] for r in tasks),
        "completed": len(tasks) - len(pending), "open": len(pending),
        "late": sum(r["late"] for r in pending), "blocked": sum(bool(r["block"]) for r in pending),
        "fixes": sum(r["source"] != "普通待办" for r in tasks),
        "future": sum(r["kind"] == "future" for r in rows),
    }


def project_breakdown(rows, period):
    groups = defaultdict(list)
    names = {}
    for row in rows:
        for ref in row["projects"]:
            names.setdefault(ref["id"], ref["name"])
            groups[ref["id"]].append(row)
    return [
        {"id": pid, "name": names[pid], **work_counts(items, period)}
        for pid, items in sorted(groups.items(), key=lambda kv: (names[kv[0]], kv[0]))
    ]


def project_label(row):
    return "、".join(ref["name"] for ref in row["projects"])


def project_focus(project_rows):
    # Keep the overview short even when the project table spans several pages.
    risks = [row["name"] for row in project_rows if row["late"] or row["blocked"]]
    if not risks:
        return ""
    names = "、".join(f"「{name}」" for name in risks[:3])
    suffix = f"等 {len(risks)} 个项目" if len(risks) > 3 else ""
    return f"{names}{suffix}有逾期或阻塞事项。"


def next_horizon(window, period):
    if period in ("month", "quarter", "year"):
        months = {"month": 1, "quarter": 3, "year": 12}[period]
        index = window.end.month - 1 + months
        y, m = window.end.year + index // 12, index % 12 + 1
        return date(y, m, calendar.monthrange(y, m)[1]) if y <= 9999 else date.max
    return window.end + min(window.end - window.start + timedelta(days=1), date.max - window.end)


def planning_text(rows, period, personal, period_type="quarter", upcoming=()):
    horizon = next_horizon(period, period_type)

    def phase(start):
        if start <= period.end.isoformat():
            return "本期已排期"
        return "下一周期已排期" if start <= horizon.isoformat() else "中长期规划"

    groups = defaultdict(list)
    for row in sorted(rows, key=lambda r: (not r["late"], r["start_date"] or r["due_date"] or "9999", r["id"])):
        due = row["due_date"]
        if row["kind"] == "future":
            label = phase(row["start_date"])
        elif row["kind"] == "open":
            label = "逾期遗留" if row["late"] else "待排期" if not due else "持续推进"
        else:
            if not row["work"].get("next_steps"):
                continue
            label = "记录的后续事项"
        parts = [row["title"], label]
        if row["source"] in ("短期整改", "长期整改"):
            parts.append(row["source"])
        if not personal:
            parts.append(row["assignee"])
        if row["kind"] == "future":
            parts.append("开始 " + row["start_date"])
        if row["kind"] == "open" and row["block"]:
            parts.append("待协调 " + row["block"])
        if due and row["kind"] in ("open", "future"):
            parts.append(("原截止 " if row["late"] else "截止 ") + due)
        if row["work"].get("next_steps"):
            parts.append(row["work"]["next_steps"])
        groups[period_heading(row)].append(item_line(*parts))
    for stage in upcoming:
        end = " 至 " + stage["end"] if stage["end"] else ""
        heading = Heading(stage["name"], stage["title"], (stage["project_id"],), stage["id"])
        groups[heading].append(item_line("里程碑排期", phase(stage["start"]), stage["start"] + end))
    return group_text(groups)


def topic_rows(rows, personal, style):
    groups = defaultdict(list)
    sections = defaultdict(list)
    for row in rows:
        if row["kind"] == "future":
            continue
        heading = period_heading(row)
        topic = (heading.project_id, heading.project) if personal else (heading.stage_id, heading.stage)
        line = delivery_line(row, personal, detail=style == "detail")
        groups[topic].append((row, heading, line))
        sections[heading].append(line)
    topics = []
    for index, ((_, name), group) in enumerate(groups.items()):
        key = f"topic-{index}"
        lines = defaultdict(list)
        for row, heading, line in group:
            row["filters"].append(key)
            subhead = Heading("", heading.stage, stage_id=heading.stage_id) if personal else Heading("")
            lines[subhead].append(line)
        topics.append({"key": key, "name": name, "body": group_text(lines), "count": len(group)})
    return topics, group_text(sections)


def render_quarter(summary, period, project):
    upcoming = []
    entries, warnings, historical = quarterly_rows(
        period, project_id=summary.project_id, person_id=summary.owner_id, upcoming=upcoming,
    )
    personal = project is None
    project_rows = project_breakdown(entries, period)
    totals = work_counts(entries, period)
    future = []
    group_kind = historical.get("kind") or (project.group.kind if project and project.group_id else "standard")
    name = "" if personal else historical.get("name", project.name)
    todo, fixes, opened, notes = [], [], [], []
    by_kind = {"task": todo, "fix": fixes, "open": opened, "note": notes, "future": future}
    for entry in entries:
        by_kind[entry["kind"]].append(entry)
        entry["filters"] = ["all"]
    metrics = []

    def metric(key, label, group, count=None):
        metrics.append({"key": key, "label": label, "value": len(group) if count is None else count})
        for row in group:
            row["filters"].append(key)

    active = [row for row in entries if row["kind"] != "future"]
    project_count = len({ref["id"] for row in active for ref in row["projects"]})
    member_count = len({row["person_id"] for row in active})
    if personal:
        metric("projects", "参与项目", active, project_count)
        metric("todos", "完成普通待办", todo)
        metric("fixes", "完成整改", fixes)
        done_parts = []
        if todo:
            done_parts.append(f"{len(todo)} 项普通待办")
        if fixes:
            done_parts.append(f"{len(fixes)} 项事件整改")
        overview = (f"本季度参与 {project_count} 个项目，完成 {'和 '.join(done_parts)}" if done_parts
                    else f"本季度参与 {project_count} 个项目，暂无已完成待办或整改")
    elif group_kind == "events":
        incidents = [row for row in active if row["event_key"]]
        count = len({row["event_key"] for row in incidents})
        short = [row for row in fixes if row["source"] == "短期整改"]
        metric("incidents", "涉及事件", incidents, count)
        metric("fixes", "完成整改", fixes)
        metric("short", "短期已完成", short)
        long_count = len(fixes) - len(short)
        fix_parts = []
        if short:
            fix_parts.append(f"{len(short)} 项短期整改")
        if long_count:
            fix_parts.append(f"{long_count} 项长期整改")
        overview = (f"本季度围绕 {count} 起事件，完成 {'和 '.join(fix_parts)}" if fix_parts
                    else f"本季度围绕 {count} 起事件开展整改跟进")
        if todo:
            overview += f"，另完成 {len(todo)} 项普通待办"
    else:
        on_time = [row for row in todo if row["due_date"] and not row["late"]]
        metric("members", "参与成员", active, member_count)
        metric("todos", "完成待办", todo)
        metric("on_time", "按期完成", on_time)
        overview = f"本季度有 {member_count} 位成员参与，完成 {len(todo)} 项普通待办"
        if on_time:
            overview += f"（其中 {len(on_time)} 项按期完成）"
        if fixes:
            overview += f"，另完成 {len(fixes)} 项事件整改"
    metric("open", "季末未完" if period.ended else "当前未完", opened)
    if future:
        metric("future", "未来已排期", future)
    for row in notes:
        row["filters"].append("notes")
    late = [row for row in opened if row["late"]]
    if notes:
        overview += f"，沉淀 {len(notes)} 篇项目经验"
    if opened:
        overview += f"。截至 {period.as_of.isoformat()}，未完成 {len(opened)} 项"
        overview += f"（其中 {len(late)} 项已逾期）。" if late else "。"
    else:
        overview += f"。截至 {period.as_of.isoformat()}，无未完成事项。"
    overview += project_focus(project_rows)
    if totals["reopened"] or totals["unverified"]:
        warnings.append(f"跨期重开 {totals['reopened']} 项，创建时间待核 {totals['unverified']} 项，分别列入涉及数。")
    if any(len(r["projects"]) > 1 for r in entries):
        warnings.append("共享整改在每个关联项目列出，总数按同一事项去重，请勿直接累加项目行。")
    topics, results = topic_rows(entries, personal, summary.style)
    risks = risk_text(opened, period.as_of, personal)
    plans = planning_text(entries, period, personal, upcoming=upcoming)
    blocks = [
        ("overview", "季度概述", overview),
        ("results", "重点贡献" if personal else "项目成果", results or "本季度暂无可核实的完成记录或项目经验。"),
        ("risks", "风险与不足", risks or "截至统计日，未发现逾期或阻塞的未完成事项。"),
        ("plans", "下季度计划" if period.ended else "后续安排", plans or "暂无待结转事项。"),
    ]
    sections = []
    for key, label, text in blocks:
        edited = key in summary.changes
        section = {"key": key, "label": label, "text": summary.changes.get(key, text), "edited": edited}
        if key == "results" and not edited and summary.style == "compact" and topics:
            section["topics"] = topics
        sections.append(section)
    rules = [
        "按完成时的跟进人和项目关联归属。同一事项季内重开后，以截止时最后一次有效状态为准。",
        "普通待办与整改分开计数。共享整改按任务去重，关联 Jira 单不另计。",
        f"未完和逾期按 {period.as_of.isoformat()} 的记录统计。缺少截止日期的事项不计入按期完成。",
    ]
    document = {
        "scope": "personal" if personal else "project", "year": summary.year, "quarter": summary.quarter,
        "project_id": summary.project_id, "title": "个人季度总结" if personal else f"{name} · 季度总结",
        "start_date": period.start.isoformat(), "end_date": period.end.isoformat(),
        "as_of": period.as_of.isoformat(), "ended": period.ended, "group_kind": group_kind,
        "project_rows": project_rows, "totals": totals,
        "style": summary.style, "metrics": metrics, "sections": sections, "warnings": warnings, "rules": rules,
        **({"layout": summary.changes["_layout"]} if summary.changes.get("_layout") == "projects" else {}),
    }
    for row in entries:
        for field in ("person_id", "event_key", "milestone", "block"):
            del row[field]
    return document, entries
