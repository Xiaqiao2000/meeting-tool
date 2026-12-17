"""Project-first reading. Keep the figures local and separate from editable model prose."""
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re

from .analytics import ratio
from .quarterly_data import ProjectProgress
from .work_items import items_for
from .writing_layout import cite


def concise(value, limit=100):
    text = " ".join((value or "").split())
    return text[:limit - 1] + "…" if len(text) > limit else text


def rate(done, total, label="整体完成度"):
    if not total:
        return f"{label} 暂无可统计任务"
    return f"{label} {ratio(done, total):g}%（{done}/{total}）"


def progress_line(stats):
    parts = [rate(stats.done, stats.total)]
    if stats.involved:
        parts.append(f"本期完成 {stats.completed}/{stats.involved} 项")
    elif stats.total:
        parts.append("本期无新增交付或在办任务")
    if stats.late:
        parts.append(f"逾期 {stats.late} 项")
    if stats.blocked:
        parts.append(f"阻塞 {stats.blocked} 项")
    return " · ".join(parts)


def stage_summary(stages):
    """Describe the project's position without attributing a teammate's tasks to this person."""
    finished = [name for name, s in stages.items() if s["done"] and not s["open"]]
    pending = [(name, s) for name, s in stages.items() if s["open"]]
    notes = []
    if finished:
        suffix = f"等 {len(finished)} 个阶段" if len(finished) > 1 else ""
        notes.append(f"「{concise(finished[0], 40)}」{suffix}本期任务已完成")
    if pending:
        name, counts = max(pending, key=lambda p: (p[1]["blocked"], p[1]["late"], p[1]["open"]))
        state = "仍有阻塞" if counts["blocked"] else "存在逾期" if counts["late"] else f"还有 {counts['open']} 项待完成"
        notes.append(f"「{concise(name, 40)}」{state}")
    return "，".join(notes) + "。" if notes else ""


def own_contribution(counts, rows):
    """Keep specific personal outcomes separate from the assessment, even on model failure."""
    delivered = [row for row in rows if row["kind"] in ("task", "fix")]
    notes = [row["title"] for row in rows if row["kind"] == "note"]
    updates = [row["work"]["progress"] for row in rows if row["kind"] == "open" and row["work"].get("progress")]
    parts = []
    if delivered:
        parts.append(f"完成 {len(delivered)}/{counts['involved']} 项")
        ranked = sorted(
            delivered,
            key=lambda r: (bool(r["work"].get("impact")), bool(r["work"].get("outcome")), r["day"]),
            reverse=True,
        )
        highlights = []
        for row in ranked:
            work = row["work"]
            detail = "，".join(filter(None, (work.get("outcome"), work.get("impact"))))
            if detail and detail not in highlights:
                highlights.append(detail)
            if len(highlights) >= 3:
                break
        if highlights:
            parts.extend(highlights)
    elif counts.get("involved"):
        parts.append(f"经办 {counts['involved']} 项，尚未完成")
    if notes:
        shown = "、".join(f"《{concise(t, 36)}》" for t in notes[:2])
        suffix = f"等 {len(notes)} 篇经验" if len(notes) > 2 else ""
        parts.append(f"发布{shown}{suffix}")
    elif updates and not delivered:
        parts.append(updates[0])
    if not parts:
        return "本人安排：已排期，暂无本期交付记录。" if counts.get("future") else ""
    return "本人贡献：" + "；".join(concise(part, 80).rstrip("。；") for part in parts) + "。"


BATCH_PATTERN = re.compile(r"第\s*\d+\s*(批|轮|次|组)")


@dataclass
class ProjectReview:
    name: str
    headline: str
    contribution: str = ""
    situation: str = ""
    # Keep the complete evidence in the request only. Each topic/phase gets a turn before repeats.
    evidence: dict = field(default_factory=lambda: defaultdict(list))

    def add(self, topic, text, phase="", priority=0):
        if text:
            self.evidence[topic].append((priority, phase, text))

    def ordered(self, topic):
        phases = defaultdict(dict)
        counts = defaultdict(lambda: defaultdict(int))
        for _, phase, text in sorted(self.evidence.get(topic, ()), key=lambda item: -item[0]):
            # Aggregate repeated numbered batches (e.g. 第1批/第2批) with an explicit count.
            key = BATCH_PATTERN.sub(r"第N\1", text)
            counts[phase][key] += 1
            phases[phase].setdefault(key, text)
        queues = []
        for phase, rows in phases.items():
            merged = []
            for key, text in rows.items():
                n = counts[phase][key]
                if n > 1 and BATCH_PATTERN.search(text):
                    unit = BATCH_PATTERN.search(text).group(1)
                    merged.append(f"{text}（同类共 {n} {unit}）")
                else:
                    merged.append(text)
            queues.append((phase, iter(merged)))
        while queues:
            remaining = []
            for phase, rows in queues:
                item = next(rows, None)
                if item is not None:
                    yield phase, item
                    remaining.append((phase, rows))
            queues = remaining

    def first(self, topic):
        return next((text for _, text in self.ordered(topic)), "")

    def top(self, topics, limit=5):
        items = []
        seen = set()
        total = 0
        for kind in topics:
            for _, text in self.ordered(kind):
                total += 1
                norm = text.strip()
                if not norm or norm in seen:
                    continue
                seen.add(norm)
                if len(items) < limit:
                    items.append((kind, norm))
        return items, max(0, len(seen) - len(items))

    def highlight(self):
        for key in ("阻塞", "已逾期", "风险", "进展", "已完成", "进行中", "未完成", "后续", "已发布", "已排期"):
            if detail := self.first(key):
                return key, detail
        return "", ""

    def facts(self, limit):
        """Round-robin across outcomes, risks and current stages, even on very uneven projects."""
        topics = ("阻塞", "已完成", "进展", "已逾期", "风险", "进行中", "未完成", "已发布", "后续", "已排期")
        queues = [(key, self.ordered(key)) for key in topics if self.evidence.get(key)]
        parts = []
        shortened = False
        while queues:
            remaining = []
            for i, (key, rows) in enumerate(queues):
                item = next(rows, None)
                if item is None:
                    continue
                phase, text = item
                allowance = min(240, limit // (len(queues) - i))
                if allowance < 18:
                    return parts, True
                stage = "「" + concise(phase, min(36, allowance // 3)) + "」" if phase else ""
                full = f"{key} {stage}{text}"
                line = concise(full, allowance)
                shortened |= len(line) < len(full)
                parts.append((key, line))
                limit -= len(line) + 1
                remaining.append((key, rows))
            queues = remaining
        return parts, shortened or len(parts) < sum(len(rows) for rows in self.evidence.values())

    def local(self, part=""):
        parts = []
        for key, lead in (("进展", ""), ("已完成", "已完成"), ("已发布", "已发布经验")):
            if (part == "current" and key != "进展") or (part == "delivery" and key != "已完成"):
                continue
            if text := self.first(key):
                parts.append(lead + concise(text, 80).rstrip("。"))
                break
        for key, lead in (("阻塞", "阻塞原因是"), ("风险", "需关注"), ("已逾期", "已逾期的工作包括"), ("进行中", "正在推进"),
                          ("未完成", "尚待处理"), ("后续", "后续安排为"), ("已排期", "已排期")):
            if part == "delivery":
                break
            if text := self.first(key):
                parts.append(lead + concise(text, 80).rstrip("。"))
                break
        return "。".join(parts) + "。" if parts else ""

    def body(self, prose=""):
        text = prose
        if not text:
            # A stage count alone doesn't explain what is holding the work up.
            text = self.situation + self.local("current") if self.situation else self.local()
        return "\n".join(filter(None, (self.headline, text, self.contribution)))


def add_work(review, status, title, phase, work, block="", late=False):
    if status == "已完成":
        details = [work.get("outcome"), work.get("impact")]
        if not any(details):
            details = [work.get("progress")]
    else:
        details = [work.get("progress")]
    detail = "，".join(filter(None, details))
    report = title + ("，" + detail if detail else "")
    review.add(status, report, phase, int(bool(detail)))
    if block and status not in ("已完成", "已排期"):
        review.add("阻塞", block + "（" + title + "）", phase, int(late))
    if work.get("next_steps"):
        review.add("后续", work["next_steps"], phase, int(bool(block)))


def period_reviews(doc, lines, reviews, progress, rows, upcoming, reports):
    personal = doc["scope"] == "personal"
    scope = {p["id"]: p for p in doc["project_rows"]}
    by_project = defaultdict(list)
    for row in rows:
        for ref in row["projects"]:
            by_project[ref["id"]].append(row)
    for pid, row in scope.items():
        progress.setdefault(pid, ProjectProgress(row["name"]))
    for pid, name, *_ in reports:
        progress.setdefault(pid, ProjectProgress(name))

    def priority(item):
        pid, stats = item
        return -stats.blocked, -stats.late, -stats.involved, stats.name, pid

    for pid, stats in sorted(progress.items(), key=priority):
        own = own_contribution(scope.get(pid, {}), by_project[pid]) if personal else ""
        review = reviews[pid] = ProjectReview(stats.name, progress_line(stats), own, stage_summary(stats.stages))
        if pid not in scope:
            cite(doc, stats.name, "项目进度", f"/projects/{pid}")
        for row in by_project[pid]:
            add_work(review, row["status"], row["title"], row["incident"] or row["milestone"] or row["source"],
                     row["work"], row["block"], row["late"])
    for stage in upcoming:
        review = reviews[stage["project_id"]]
        review.add("已排期", stage["start"] + " " + stage["title"])
        if personal and not review.contribution:
            review.contribution = "本人安排：负责后续里程碑「" + concise(stage["title"], 50) + "」。"
    for pid, _, stage, outcome, risk, plan in reports:
        for key, value in (("进展", outcome), ("风险", risk), ("后续", plan)):
            reviews[pid].add(key, value, stage)
    single_project = bool(doc.get("project_id")) and len(reviews) == 1
    risk_blocks, plan_blocks = [], []
    for review in reviews.values():
        issues, more_issues = review.top(("阻塞", "已逾期", "风险"), limit=5)
        if issues:
            rows_r = [f"- [{kind}] {concise(text, 120)}" for kind, text in issues]
            if more_issues:
                rows_r.append(f"- 另有 {more_issues} 项风险事项，请展开来源核对。")
            if not single_project:
                rows_r.insert(0, f"【{review.name}】")
            risk_blocks.append("\n".join(rows_r))
        plans, more_plans = review.top(("后续", "已排期"), limit=5)
        if plans:
            rows_p = [f"- {concise(text, 120)}" for _, text in plans]
            if more_plans:
                rows_p.append(f"- 另有 {more_plans} 项后续安排，请展开来源核对。")
            if not single_project:
                rows_p.insert(0, f"【{review.name}】")
            plan_blocks.append("\n".join(rows_p))
    if risk_blocks:
        lines["risks"].append("\n\n".join(risk_blocks))
    if plan_blocks:
        lines["plans"].append("\n\n".join(plan_blocks))
    # Changes to unselected evidence must still invalidate a draft and an in-flight generation.
    doc["evidence_hash"] = sha256(json.dumps([rows, upcoming, reports], sort_keys=True).encode()).hexdigest()


def current_counts(user, ids):
    result = {pid: [0, 0] for pid in ids}
    for row in items_for(user, scope="all", project_ids=list(ids), archived=None, stats_only=True):
        for pid in set(row["project_ids"]):
            result[pid][0] += 1
            result[pid][1] += int(row["status"] == "done")
    return result


def live_reviews(reviews, names, rows, label="整体完成度", *, overall=None):
    """Use the exact task set of a dashboard, meeting or filtered view. Shared fixes count once per project."""
    grouped = defaultdict(list)
    for item in rows:
        for pid in set(item.get("project_ids") or [item["project_id"]]):
            grouped[pid].append(item)
    for pid, name in names.items():
        items = grouped[pid]
        done = sum(r["status"] == "done" for r in items)
        headline = rate(done, len(items), label)
        if overall is not None:
            total, completed = overall[pid]
            scope = "会议范围" if label == "会议范围完成度" else "筛选范围"
            count = f"{scope}完成 {done}/{len(items)} 项" if items else f"{scope}内暂无任务"
            headline = rate(completed, total) + " · " + count
        review = reviews[pid] = ProjectReview(name, headline)
        for row in items:
            status = ("已完成" if row["status"] == "done" else "已逾期" if row.get("overdue")
                      else "进行中" if row["status"] == "doing" else "未完成")
            phase = row.get("milestone_title") or row.get("event_title") or ""
            add_work(review, status, row["title"], phase, row, row.get("block_reason"), row.get("overdue"))


def render_reviews(doc, reviews, prose=None):
    prose = prose or {}
    if "outline" in doc:
        if "evidence_hash" not in doc:
            sources = [(pid, review.evidence) for pid, review in reviews.items()]
            doc["evidence_hash"] = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
        parts = [item for item in doc.get("analysis", []) if not item["key"].startswith("project-")]
        projects = [{"key": f"project-{pid}", "label": review.name, "text": review.body(prose.get(pid)),
                     "source": "llm" if pid in prose else "records"} for pid, review in reviews.items()]
        position = int(bool(parts and parts[0]["key"] == "overview"))
        doc["analysis"] = parts[:position] + projects + parts[position:]
    elif reviews:
        single_project = bool(doc.get("project_id")) and len(reviews) == 1
        if single_project:
            pid, review = next(iter(reviews.items()))
            doc["sections"][1]["text"] = review.body(prose.get(pid))
        else:
            doc["sections"][1]["text"] = "\n\n".join(
                f"【{review.name}】\n{review.body(prose.get(pid))}" for pid, review in reviews.items()
            )
