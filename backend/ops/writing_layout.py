"""Keep project and stage boundaries independent of generated prose and display names."""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Heading:
    project: str
    stage: str = ""
    project_id: object = None
    stage_id: object = None


def item_line(*fields):
    return "- " + " · ".join(value for value in fields if value)


def group_projects(groups):
    projects = {}
    for heading, items in groups.items():
        project = Heading(heading.project, project_id=heading.project_id)
        rows = projects.setdefault(project, [])
        if heading.stage:
            rows.append(f"「{heading.stage}」")
        rows.extend(items)
    return projects


def group_text(groups, leads=None):
    blocks = []
    for project, lines in group_projects(groups).items():
        rows = [f"【{project.project}】"] if project.project else []
        if leads and project in leads:
            rows.append(leads[project])
        blocks.append("\n".join(rows + lines))
    return "\n\n".join(blocks)


def period_heading(row):
    refs = row["projects"]
    stage = row["incident"] or row["milestone"] or ("项目经验" if row["kind"] == "note" else "项目事项")
    return Heading("、".join(ref["name"] for ref in refs), stage, tuple(r["id"] for r in refs),
                   row["event_key"] or row["milestone_id"])


def delivery_line(row, personal, *, detail=True):
    finished = row["kind"] in ("task", "fix")
    date = row["day"] if finished or row["kind"] == "note" else ""
    fields = [row["title"], row["source"] if row["source"] not in ("普通待办", "项目经验") else "",
              "" if personal else row["assignee"], row["status"],
              ("完成 " if finished else "发布 ") + date if date and detail else "",
              "截止 " + row["due_date"] if row["due_date"] and (detail or not finished) else ""]
    for key, label in (("progress", "进展"), ("outcome", "成果"), ("impact", "效果")):
        if row["work"].get(key) and (detail or (key == "progress") != finished):
            fields.append(label + " " + row["work"][key])
    return item_line(*fields)


def risk_text(rows, as_of, personal):
    groups = {}
    for row in rows:
        if row["kind"] != "open" or not (row["late"] or row["block"]):
            continue
        due = row["due_date"]
        overdue = f"已逾期 {(as_of - date.fromisoformat(due)).days} 天" if row["late"] else ""
        groups.setdefault(period_heading(row), []).append(item_line(
            row["title"], "" if personal else row["assignee"], "截止 " + due if due else "",
            overdue, "阻塞原因 " + row["block"] if row["block"] else "",
        ))
    return group_text(groups)


class Outline:
    """One set of rows feeds the quick view and the four-section saved/exported version."""

    def __init__(self):
        self.projects = {}

    def add(self, heading, title, route, *, owner="", due="", status="", flags=(), detail="",
            section="results", urgent=False):
        item = {"title": title, "owner": owner or "", "due_date": due or "", "status": status,
                "flags": list(flags), "detail": detail or "", "route": route}
        stages = self.projects.setdefault((heading.project_id, heading.project), {})
        stages.setdefault(heading, []).append((urgent, section, item))
        return item

    def finish(self, doc, lines):
        outline = []
        sections = {key: {} for key in ("results", "risks", "plans")}
        for (_, name), stages in self.projects.items():
            parts = []
            for heading, rows in stages.items():
                rows.sort(key=lambda row: (not row[0], row[2]["status"] == "已完成", row[2]["due_date"] or "9999"))
                parts.append({"title": heading.stage, "items": [item for _, _, item in rows]})
                for _, key, item in rows:
                    sections[key].setdefault(heading, []).append(item_line(
                        item["title"], item["owner"], "截止 " + item["due_date"] if item["due_date"] else "",
                        item["status"], *item["flags"], item["detail"],
                    ))
            urgent = any(is_urgent for rows in stages.values() for is_urgent, _, _ in rows)
            outline.append({"title": name, "urgent": urgent, "stages": parts})
        for key, groups in sections.items():
            if groups:
                lines[key].append(group_text(groups))
        doc["outline"] = sorted(outline, key=lambda project: not project["urgent"])
        doc["brief"] = "\n".join(lines["overview"])


def cite(doc, title, subtitle, route):
    doc["citations"].append({"title": title, "subtitle": subtitle, "route": route})


def metric(doc, key, label, value):
    doc["metrics"].append({"key": key, "label": label, "value": value})
