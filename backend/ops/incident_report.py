"""Incident report 7-step template, AI drafting, 5-point quality audit, SRE group review, export & auto-task generation."""

import ast
from datetime import timedelta
from http.client import HTTPException
from io import BytesIO
import json
import re

from docx import Document
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header

from . import model_selection, model_transport
from .assistant_failures import GatewayFailure
from .http import Problem, audit, boolean, choice, date_field, endpoint, permit, require, stamp, text_field
from .jira_create_api import create_url_configured, direct_configured, gateway_enabled
from .models import EventRemediation, Incident, Person, Project, ProjectEvent, RemediationJira, RemediationTask
from .remediation import assignee, can_manage, changed, detail_json, new_case, owner_of, source_and_case, task_json
from .remediation_jira import event_create_fields
from .runtime_log import event as log_event, request_id
from .todo_excel import PRIORITIES

REPORT_STAGES = ("draft", "sre_approved", "ai_checked", "published")

QUALITY_CRITERIA = (
    ("scenario_clear", 1, "故障/应急场景表述是否清晰"),
    ("business_impact", 2, "故障/应急场景是否影响业务"),
    ("steps_clear", 3, "故障/应急步骤是否清晰"),
    ("one_click_recovery", 4, "是否提供一键恢复方案"),
    ("service_capability", 5, "是否提供服务化能力"),
)

_TIME_LINE_RE = re.compile(
    r"^(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+)?(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[—\-~至]+\s*\d{1,2}:\d{2}(?::\d{2})?)?)\s*[：:\s]*(.+)$"
)
_NUMBERED_PREFIX_RE = re.compile(r"^\s*(?:[（(]?\d+[）).、．]|[-•*·])\s*")
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_RECOVERY_KEYWORDS = ("一键", "自动恢复", "自动拉起", "自动切换", "脚本", "预案", "容灾切换", "自动化恢复", "自愈")
_SERVICE_KEYWORDS = ("服务化", "平台化", "自动化", "工具", "接口", "编排", "能力建设", "自服务", "巡检", "监控告警", "校验")
_NO_IMPACT_KEYWORDS = ("无业务影响", "暂无业务影响", "未影响业务", "不影响业务", "无影响", "未造成业务影响")
_HAS_IMPACT_KEYWORDS = ("影响业务", "延迟", "中断", "失败", "超时", "报错", "不可用", "降级", "受影响", "异常")


def _clean_str(value, limit=4000):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if item is not None and str(item).strip()]
        return "\n".join(parts).strip()[:limit]
    if not isinstance(value, str):
        value = str(value)
    text = value.strip()
    if len(text) >= 4 and text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, list) and parsed and all(isinstance(x, str) for x in parsed):
                text = "\n".join(x.strip() for x in parsed if x.strip())
        except (ValueError, SyntaxError):
            pass
    return text[:limit]


def _safe_iso_date(value):
    text = _clean_str(value, 20)
    if not text:
        return ""
    m = _DATE_RE.search(text)
    if not m:
        return ""
    try:
        parsed = date_field(m.group(1))
        return parsed.isoformat() if parsed else ""
    except Problem:
        return ""


def _people_lookup():
    by_user = {}
    by_name = {}
    for p in Person.objects.filter(is_active=True).exclude(role="pending").only("username", "first_name"):
        display = p.first_name or p.username
        by_user[p.username] = display
        if display and display not in by_name:
            by_name[display] = (p.username, display)
    return by_user, by_name


def _default_owner_pair(event, case=None):
    owner = owner_of(event, case) if event else None
    if owner and owner.is_active and owner.username != "admin":
        return owner.username, (owner.first_name or owner.username)
    if event and event.project_id and getattr(event, "project", None):
        rep = event.project.reporter
        if rep and rep.is_active:
            return rep.username, (rep.first_name or rep.username)
    if owner:
        return owner.username, (owner.first_name or owner.username)
    return "", ""


def normalize_plan_items(
    raw_items,
    *,
    default_assignee="",
    default_assignee_name="",
    default_start="",
    default_end="",
    default_priority="medium",
    valid_task_ids=None,
):
    """Normalize structured plan items: title(事), assignee(跟进人), start_date, end_date, priority, optional jira_key & task_id."""
    if not isinstance(raw_items, list):
        return []
    by_user, by_name = _people_lookup()
    out = []
    for row in raw_items[:30]:
        if not isinstance(row, dict):
            continue
        title = _clean_str(row.get("title"), 200)
        raw_assignee = _clean_str(row.get("assignee"), 150)
        raw_name = _clean_str(row.get("assignee_name"), 150)
        start_d = _safe_iso_date(row.get("start_date"))
        end_d = _safe_iso_date(row.get("end_date") or row.get("due_date"))
        prio = row.get("priority") if row.get("priority") in ("urgent", "high", "medium", "low") else default_priority
        jira_key = _clean_str(row.get("jira_key"), 100)
        raw_tid = row.get("task_id")
        task_id = raw_tid if isinstance(raw_tid, int) and not isinstance(raw_tid, bool) and raw_tid > 0 else None
        if task_id is not None and valid_task_ids is not None and task_id not in valid_task_ids:
            task_id = None
        if not title and not raw_assignee and not start_d and not end_d and not jira_key:
            continue

        # Resolve assignee username & display name gracefully (preserve blank when no default is requested)
        resolved_user = ""
        resolved_name = ""
        if raw_assignee in by_user:
            resolved_user, resolved_name = raw_assignee, by_user[raw_assignee]
        elif raw_assignee in by_name:
            resolved_user, resolved_name = by_name[raw_assignee]
        elif raw_name in by_name:
            resolved_user, resolved_name = by_name[raw_name]
        elif raw_assignee:
            resolved_user, resolved_name = raw_assignee, (raw_name or raw_assignee)
        elif default_assignee:
            resolved_user, resolved_name = default_assignee, (default_assignee_name or by_user.get(default_assignee, default_assignee))

        if start_d and end_d and start_d > end_d:
            end_d = start_d

        item_out = {
            "title": title,
            "assignee": resolved_user,
            "assignee_name": resolved_name,
            "start_date": start_d or default_start,
            "end_date": end_d or default_end,
            "priority": prio,
            "jira_key": jira_key,
        }
        if task_id is not None:
            item_out["task_id"] = task_id
        out.append(item_out)
    return out


def format_plan_items_text(items):
    """Format structured plan items into clean standardized lines for EventRemediation.short_plan / long_plan."""
    lines = []
    for idx, item in enumerate(items or [], start=1):
        title = _clean_str(item.get("title"), 200)
        if not title:
            continue
        who = _clean_str(item.get("assignee_name") or item.get("assignee"), 80)
        sd = _clean_str(item.get("start_date"), 20)
        ed = _clean_str(item.get("end_date"), 20)
        jira_key = _clean_str(item.get("jira_key"), 100)
        parts = [f"{idx}、事项：{title}"]
        if who:
            parts.append(f"跟进人：{who}")
        if sd:
            parts.append(f"开始时间：{sd}")
        if ed:
            parts.append(f"结束时间：{ed}")
        if jira_key:
            parts.append(f"Jira：{jira_key}")
        lines.append("｜".join(parts))
    return "\n".join(lines)[:4000]


def parse_plan_text_to_items(raw_text, *, default_assignee="", default_assignee_name="", default_start="", default_end="", default_priority="medium"):
    """Parse either standardized `事项｜跟进人｜开始时间｜结束时间｜Jira` lines or plain numbered lines into structured items."""
    text = _clean_str(raw_text, 4000)
    if not text:
        return []
    raw_rows = []
    for line in re.split(r"[\r\n]+", text):
        cleaned = _NUMBERED_PREFIX_RE.sub("", line.strip()).strip().rstrip("；;。")
        if len(cleaned) < 2:
            continue
        if "｜" in cleaned or "|" in cleaned or re.match(r"^(?:事项|内容|任务)[：:]", cleaned):
            parts = [p.strip() for p in re.split(r"[｜|]+", cleaned) if p.strip()]
            title = ""
            who = ""
            sd = ""
            ed = ""
            jira_key = ""
            for part in parts:
                if re.match(r"^(?:事项|事|内容|任务)[：:]", part):
                    title = re.sub(r"^(?:事项|事|内容|任务)[：:]\s*", "", part).strip()
                elif re.match(r"^(?:跟进人|负责人|经办人)[：:]", part):
                    who = re.sub(r"^(?:跟进人|负责人|经办人)[：:]\s*", "", part).strip()
                    if who in ("待指派", "待定", "—", "-"):
                        who = ""
                elif re.match(r"^(?:开始时间|开始日期|起始时间)[：:]", part):
                    sd = _safe_iso_date(part)
                elif re.match(r"^(?:结束时间|结束日期|截止时间|截止日期|完成时间)[：:]", part):
                    ed = _safe_iso_date(part)
                elif re.match(r"^(?:jira|jira任务|jira单号)[：:]", part, re.IGNORECASE):
                    jira_key = re.sub(r"^(?:jira|jira任务|jira单号)[：:]\s*", "", part, flags=re.IGNORECASE).strip()
                    if jira_key in ("—", "-", "无"):
                        jira_key = ""
                elif not title:
                    title = part
            if title:
                raw_rows.append({
                    "title": title,
                    "assignee": who,
                    "start_date": sd,
                    "end_date": ed,
                    "priority": default_priority,
                    "jira_key": jira_key,
                })
        else:
            raw_rows.append({
                "title": cleaned,
                "assignee": "",
                "start_date": "",
                "end_date": "",
                "priority": default_priority,
                "jira_key": "",
            })
    return normalize_plan_items(
        raw_rows,
        default_assignee=default_assignee,
        default_assignee_name=default_assignee_name,
        default_start=default_start,
        default_end=default_end,
        default_priority=default_priority,
    )


def revise_plan_text(report, key, value):
    """Retain server-only identifiers when the legacy plain text editor saves a plan."""
    items_key = key + "_items"
    items = parse_plan_text_to_items(value, default_priority="high" if key == "short_plan" else "medium")
    remaining = list(items)
    previous = report.get(items_key) or []

    def identity(row):
        return tuple(row.get(field, "") for field in ("title", "assignee", "start_date", "end_date"))

    # A title that was duplicated before the edit is still ambiguous even if
    # just one candidate remains. Resolve bound records before unbound ideas.
    for saved in sorted(previous, key=lambda item: not item.get("task_id")):
        siblings = [row for row in previous if row.get("title") == saved.get("title")]
        matches = [row for row in remaining if row["title"] == saved.get("title")]
        if len(siblings) > 1 or len(matches) > 1:
            matches = [row for row in matches if identity(row) == identity(saved)]
            if len(matches) > 1 or sum(identity(row) == identity(saved) for row in siblings) > 1:
                matches = [row for row in matches if saved.get("jira_key") and row["jira_key"] == saved["jira_key"]]
        if saved.get("task_id"):
            require(len(matches) == 1 and (not matches[0]["jira_key"] or
                    matches[0]["jira_key"] == saved.get("jira_key")),
                    "方案说明无法保留已生成的待办，请在事件报告中编辑对应事项", 409)
            matches[0]["task_id"] = saved["task_id"]
            matches[0]["jira_key"] = saved.get("jira_key", "")
        if len(matches) == 1:
            matches[0]["priority"] = saved.get("priority", matches[0]["priority"])
            remaining.remove(matches[0])
    report[key] = value
    report[items_key] = items


def _normalize_timeline(raw):
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw[:60]:
        if isinstance(item, dict):
            t = _clean_str(item.get("time"), 60)
            actor = _clean_str(item.get("actor"), 80)
            action = _clean_str(item.get("action"), 600)
            if t or actor or action:
                rows.append({"time": t, "actor": actor, "action": action})
        elif isinstance(item, str) and item.strip():
            m = _TIME_LINE_RE.match(item.strip())
            if m:
                rows.append({"time": m.group(1).strip()[:60], "actor": "", "action": m.group(2).strip()[:600]})
            else:
                rows.append({"time": "", "actor": "", "action": item.strip()[:600]})
    return rows


def _format_numbered_steps(raw_text):
    text = _clean_str(raw_text, 6000)
    if not text:
        return ""
    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
    if len(lines) == 1 and re.search(r"[；;]", lines[0]):
        parts = [p.strip() for p in re.split(r"[；;]+", lines[0]) if p.strip()]
        if len(parts) > 1:
            lines = parts
    formatted = []
    for idx, line in enumerate(lines, start=1):
        body = _NUMBERED_PREFIX_RE.sub("", line).strip()
        if body:
            formatted.append(f"{idx}、{body}")
    return "\n".join(formatted)


def _extract_initial_timeline(event):
    rows = []
    occurred = timezone.localtime(event.occurred_at).strftime("%H:%M") if event.occurred_at else ""
    incident = event.incident
    raw_desc = (incident.reason if incident else event.description) or ""
    raw_handle = (incident.handle_process if incident else "") or ""

    for src in (raw_desc, raw_handle):
        for line in re.split(r"[\r\n]+", src):
            line = line.strip()
            if not line:
                continue
            m = _TIME_LINE_RE.match(line)
            if m:
                t = m.group(1).strip()
                rest = m.group(2).strip()
                rows.append({"time": t[:60], "actor": "值班SRE/监控", "action": rest[:500]})

    if not rows:
        if occurred or raw_desc:
            rows.append({
                "time": occurred or "待补充",
                "actor": "监控/值班人员",
                "action": f"发现事件：{_clean_str(raw_desc, 220)}",
            })
        if raw_handle:
            steps = [s.strip() for s in re.split(r"[\r\n；;]+", raw_handle) if s.strip()]
            for step in steps[:4]:
                rows.append({
                    "time": "处置中",
                    "actor": "系统SRE",
                    "action": _NUMBERED_PREFIX_RE.sub("", step).strip()[:300],
                })
    return rows[:20]


def seed_report_from_event(event, existing_short="", existing_long="", *, case=None):
    """Build structured first-draft 7-section report from pulled/manual event facts."""
    incident = event.incident
    desc = _clean_str((incident.reason if incident else event.description) or event.title, 4000)
    handle = _clean_str(incident.handle_process if incident else "", 6000)
    affected = _clean_str(incident.affected_service if incident else "", 2000)
    reason_type = _clean_str(incident.reason_type if incident else "", 200)
    level = _clean_str(incident.level if incident else "", 80)
    systems = [event.system] if event.system else []
    occurred_str = timezone.localtime(event.occurred_at).strftime("%Y-%m-%d %H:%M") if event.occurred_at else ""

    today = timezone.localdate()
    today_iso = today.isoformat()
    short_end_iso = (today + timedelta(days=7)).isoformat()
    long_end_iso = (today + timedelta(days=30)).isoformat()
    def_user, def_name = _default_owner_pair(event, case)

    scenario_bits = []
    if occurred_str:
        scenario_bits.append(f"【事件发现】{occurred_str} 发生生产事件")
    if level or systems:
        meta = " / ".join(filter(None, [f"级别：{level}" if level else "", f"涉及系统：{', '.join(systems)}" if systems else ""]))
        if meta:
            scenario_bits.append(f"（{meta}）")
    scenario_header = "".join(scenario_bits)
    if scenario_header and desc and not desc.startswith("【"):
        scenario = f"{scenario_header}：{desc}"
    else:
        scenario = desc or event.title

    if reason_type:
        conclusion = f"初步原因为【{reason_type}】：{desc[:300]}（请系统 SRE 补充根因定位细节与触发链路）。"
    else:
        conclusion = f"结合事件现象初步分析：{desc[:300]}（请系统 SRE 核实并补充确切根因）。"

    handling = _format_numbered_steps(handle) if handle else "1、请系统 SRE 补充现场应急止血与恢复操作步骤。"

    short_items = parse_plan_text_to_items(
        existing_short,
        default_assignee=def_user,
        default_assignee_name=def_name,
        default_start=today_iso,
        default_end=short_end_iso,
        default_priority="high",
    )
    if not short_items:
        short_items = normalize_plan_items(
            [
                {
                    "title": "核查当前受影响组件/批次状态，完成双人复核确保业务稳定",
                    "assignee": def_user,
                    "assignee_name": def_name,
                    "start_date": today_iso,
                    "end_date": (today + timedelta(days=3)).isoformat(),
                    "priority": "high",
                },
                {
                    "title": "沉淀本次异常场景的应急处置手册与一键恢复脚本",
                    "assignee": def_user,
                    "assignee_name": def_name,
                    "start_date": today_iso,
                    "end_date": short_end_iso,
                    "priority": "high",
                },
            ],
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=short_end_iso,
            default_priority="high",
        )

    long_items = parse_plan_text_to_items(
        existing_long,
        default_assignee=def_user,
        default_assignee_name=def_name,
        default_start=today_iso,
        default_end=long_end_iso,
        default_priority="medium",
    )
    if not long_items:
        long_items = normalize_plan_items(
            [
                {
                    "title": "完善变更前技术验证与上下游链路完整性自动校验机制",
                    "assignee": def_user,
                    "assignee_name": def_name,
                    "start_date": today_iso,
                    "end_date": (today + timedelta(days=21)).isoformat(),
                    "priority": "medium",
                },
                {
                    "title": "建设异常监控告警与服务化自动巡检恢复能力",
                    "assignee": def_user,
                    "assignee_name": def_name,
                    "start_date": today_iso,
                    "end_date": long_end_iso,
                    "priority": "medium",
                },
            ],
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=long_end_iso,
            default_priority="medium",
        )

    short_plan = _clean_str(existing_short, 4000) or format_plan_items_text(short_items)
    long_plan = _clean_str(existing_long, 4000) or format_plan_items_text(long_items)

    if affected:
        impact_scope = f"受影响业务/服务：{affected}。"
    elif systems:
        impact_scope = f"涉及系统：{', '.join(systems)}，请系统 SRE 明确是否影响业务及具体时长/交易量。"
    else:
        impact_scope = "请系统 SRE 明确本次事件是否影响业务、受影响功能模块及持续时间。"

    timeline = _extract_initial_timeline(event)
    analysis_path = (
        f"从事件发生（{occurred_str or '待补充时间'}）到定位有效线索耗时约【待补充】分钟：\n"
        f"1、通过告警/巡检信息确认异常范围（{affected or (', '.join(systems) if systems else '待补充系统')}）；\n"
        f"2、排查日志、变更记录与上下游依赖链路，定位异常原因；\n"
        f"3、评估并执行现场应急处置恢复。"
    )

    return {
        "scenario": scenario[:4000],
        "conclusion": conclusion[:4000],
        "handling": handling[:6000],
        "short_plan": short_plan[:4000],
        "long_plan": long_plan[:4000],
        "short_plan_items": short_items,
        "long_plan_items": long_items,
        "impact_scope": impact_scope[:3000],
        "timeline": timeline,
        "analysis_path": analysis_path[:4000],
        "generated_by": "template",
        "generated_at": stamp(timezone.now()),
        "model_label": "结构化模板自动填充",
    }


def _enrich_plan_items_with_tasks(items, task_map):
    """Sync live RemediationTask / RemediationJira status back onto plan items linked via task_id."""
    enriched = []
    for it in items or []:
        row = dict(it)
        tid = row.get("task_id")
        if tid and tid in task_map:
            t = task_map[tid]
            job = getattr(t, "jira", None)
            row["task_id"] = t.pk
            row["sync_state"] = job.state if job else "unlinked"
            row["jira_status"] = job.jira_status if job else ""
            if job and job.jira_key:
                row["jira_key"] = job.jira_key
        elif tid is not None:
            # Linked remediation task was deleted; release binding so the row can generate again
            row.pop("task_id", None)
            row["sync_state"] = ""
            row["jira_status"] = ""
        enriched.append(row)
    return enriched


def normalized_report(event, case, *, tasks=None):
    """Return a complete 7-section report payload with structured short_plan_items & long_plan_items."""
    raw = case.report_data if (case and isinstance(case.report_data, dict)) else {}
    short_val = (case.short_plan if case else "") or raw.get("short_plan") or ""
    long_val = (case.long_plan if case else "") or raw.get("long_plan") or ""

    if not raw or not any(raw.get(k) for k in ("scenario", "conclusion", "handling", "impact_scope")):
        seeded = seed_report_from_event(event, existing_short=short_val, existing_long=long_val, case=case)
        raw = {**seeded, **raw}
        short_val = raw.get("short_plan") or short_val
        long_val = raw.get("long_plan") or long_val

    if tasks is None and case and case.pk:
        tasks = list(case.tasks.select_related("jira"))
    task_map = {t.pk: t for t in (tasks or [])}

    # Preserve blank assignee / start_date / end_date on user-edited items (supports idea-only draft saving).
    short_items = normalize_plan_items(
        raw.get("short_plan_items"),
        default_priority="high",
    )
    if not short_items and short_val and "short_plan_items" not in raw:
        short_items = parse_plan_text_to_items(
            short_val,
            default_priority="high",
        )
    long_items = normalize_plan_items(
        raw.get("long_plan_items"),
        default_priority="medium",
    )
    if not long_items and long_val and "long_plan_items" not in raw:
        long_items = parse_plan_text_to_items(
            long_val,
            default_priority="medium",
        )

    short_items = _enrich_plan_items_with_tasks(short_items, task_map)
    long_items = _enrich_plan_items_with_tasks(long_items, task_map)

    return {
        "scenario": _clean_str(raw.get("scenario"), 4000),
        "conclusion": _clean_str(raw.get("conclusion"), 4000),
        "handling": _clean_str(raw.get("handling"), 6000),
        "short_plan": _clean_str(short_val, 4000) or format_plan_items_text(short_items),
        "long_plan": _clean_str(long_val, 4000) or format_plan_items_text(long_items),
        "short_plan_items": short_items,
        "long_plan_items": long_items,
        "impact_scope": _clean_str(raw.get("impact_scope"), 3000),
        "timeline": _normalize_timeline(raw.get("timeline")),
        "analysis_path": _clean_str(raw.get("analysis_path"), 4000),
        "generated_by": raw.get("generated_by") or "manual",
        "generated_at": raw.get("generated_at"),
        "model_label": raw.get("model_label") or "",
        "notice": raw.get("notice") or "",
        "sre_reviewed_by": raw.get("sre_reviewed_by") or "",
        "sre_reviewed_by_name": raw.get("sre_reviewed_by_name") or "",
        "sre_reviewed_at": raw.get("sre_reviewed_at"),
        "sre_review_note": raw.get("sre_review_note") or "",
    }


def _parse_json_object(raw_text):
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty model output")
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Model output is not a JSON object")
    return parsed


def _resolve_llm(user, model_id="", *, action="generate"):
    if model_id == "local":
        return None
    try:
        return model_selection.resolve(user, model_id or "", scene="event", action=action)
    except Problem:
        return None


def _run_llm_json(cfg, system_prompt, user_prompt):
    model_selection.check_before_send(cfg, scene="event", action="generate")
    raw = model_transport.request_completion(
        cfg,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    return _parse_json_object(raw)


def _event_facts_text(event, report=None):
    incident = event.incident
    occurred = timezone.localtime(event.occurred_at).strftime("%Y-%m-%d %H:%M:%S") if event.occurred_at else "未知"
    parts = [
        f"事件编号：{incident.jira_key if incident else f'MANUAL-{event.pk}'}",
        f"事件标题：{event.title}",
        f"发生时间：{occurred}",
        f"事件级别：{(incident.level if incident else '') or '未标注'}",
        f"涉及系统：{event.system or '未标注'}",
        f"影响服务：{(incident.affected_service if incident else '') or '未标注'}",
        f"原因分类：{(incident.reason_type if incident else '') or '未标注'}",
        f"拉取的故障现象描述：\n{(incident.reason if incident else event.description) or '无'}",
        f"拉取的现场应急处置步骤：\n{(incident.handle_process if incident else '') or '无'}",
    ]
    if report:
        tl = "\n".join(
            f"- {row.get('time', '')} | {row.get('actor', '')} | {row.get('action', '')}"
            for row in (report.get("timeline") or [])
        ) or "无"
        sp_text = format_plan_items_text(report.get("short_plan_items")) or report.get("short_plan", "")
        lp_text = format_plan_items_text(report.get("long_plan_items")) or report.get("long_plan", "")
        parts.extend([
            "\n--- 当前事件报告内容 ---",
            f"一、场景描述：\n{report.get('scenario', '')}",
            f"二、结论：\n{report.get('conclusion', '')}",
            f"三、处置方式：\n{report.get('handling', '')}",
            f"四、改进计划 - 短期解决方案：\n{sp_text}",
            f"四、改进计划 - 长期解决方案：\n{lp_text}",
            f"五、影响范围：\n{report.get('impact_scope', '')}",
            f"六、事件发生过程：\n{tl}",
            f"七、事件分析过程（排查路径）：\n{report.get('analysis_path', '')}",
        ])
    return "\n".join(parts)


def generate_report_draft(user, event, case, *, model_id=""):
    """Generate v1 7-step incident report using LLM if configured, falling back to structured template."""
    base = seed_report_from_event(
        event, case=case,
        existing_short=case.short_plan if case else "",
        existing_long=case.long_plan if case else "",
    )
    cfg = _resolve_llm(user, model_id, action="event_report_draft")
    if not cfg:
        base["notice"] = "当前未启用大模型，已基于事件拉取事实按标准 7 步模板自动填充初稿，请系统 SRE 补充完善。"
        return base

    today = timezone.localdate()
    today_iso = today.isoformat()
    short_end_iso = (today + timedelta(days=7)).isoformat()
    long_end_iso = (today + timedelta(days=30)).isoformat()
    def_user, def_name = _default_owner_pair(event, case)

    system_prompt = (
        "你是资深金融级系统 SRE 专家，负责依据采集到的生产事件事实撰写规范的《OPS 生产事件报告》第一版初稿。\n"
        f"今天是 {today_iso}，默认跟进人为「{def_name or def_user or '系统SRE'}」。\n"
        "严格遵循以下规则：\n"
        "1. 不得编造原始记录中不存在的精确时间点、真实姓名或虚假工单号；未知细节可用【待SRE补充】标注。\n"
        "2. 「一、场景描述」必须整合原始故障现象描述；「三、处置方式」必须基于现场应急处置步骤整理为清晰的编号步骤。\n"
        "3. 「四、改进计划」必须拆分为结构化数组 short_plan_items（短期解决方案）和 long_plan_items（长期解决方案），"
        "每条包含 title（具体整改事项）、assignee（跟进人）、start_date（YYYY-MM-DD）、end_date（YYYY-MM-DD）、priority（urgent|high|medium|low），方便直接一键转为 Jira 任务。\n"
        "4. 「六、事件发生过程」是数组 timeline，每项只包含 time、actor、action 三个字段（只记录时间、人物、动作）。\n"
        "5. 只输出合法 JSON 对象，字段严格包含：scenario, conclusion, handling, short_plan_items, long_plan_items, impact_scope, timeline, analysis_path。"
    )
    user_prompt = (
        "请根据以下事件采集数据，生成第一版规范事件报告 JSON：\n\n"
        + _event_facts_text(event)
    )
    try:
        parsed = _run_llm_json(cfg, system_prompt, user_prompt)
        label = model_selection.identity(cfg).get("model_label") or "AI 大模型"
        short_items = normalize_plan_items(
            parsed.get("short_plan_items"),
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=short_end_iso,
            default_priority="high",
        )
        if not short_items and parsed.get("short_plan"):
            short_items = parse_plan_text_to_items(
                parsed.get("short_plan"),
                default_assignee=def_user,
                default_assignee_name=def_name,
                default_start=today_iso,
                default_end=short_end_iso,
                default_priority="high",
            )
        long_items = normalize_plan_items(
            parsed.get("long_plan_items"),
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=long_end_iso,
            default_priority="medium",
        )
        if not long_items and parsed.get("long_plan"):
            long_items = parse_plan_text_to_items(
                parsed.get("long_plan"),
                default_assignee=def_user,
                default_assignee_name=def_name,
                default_start=today_iso,
                default_end=long_end_iso,
                default_priority="medium",
            )
        # Model output cannot establish local or external issue links. Only user
        # confirmation and the saved report are authoritative for those fields.
        for item in short_items + long_items:
            item.pop("task_id", None)
            item["jira_key"] = ""
        short_items = short_items or base["short_plan_items"]
        long_items = long_items or base["long_plan_items"]

        return {
            "scenario": _clean_str(parsed.get("scenario"), 4000) or base["scenario"],
            "conclusion": _clean_str(parsed.get("conclusion"), 4000) or base["conclusion"],
            "handling": _clean_str(parsed.get("handling"), 6000) or base["handling"],
            "short_plan_items": short_items,
            "long_plan_items": long_items,
            "short_plan": format_plan_items_text(short_items) or base["short_plan"],
            "long_plan": format_plan_items_text(long_items) or base["long_plan"],
            "impact_scope": _clean_str(parsed.get("impact_scope"), 3000) or base["impact_scope"],
            "timeline": _normalize_timeline(parsed.get("timeline")) or base["timeline"],
            "analysis_path": _clean_str(parsed.get("analysis_path"), 4000) or base["analysis_path"],
            "generated_by": "ai",
            "generated_at": stamp(timezone.now()),
            "model_label": label,
            "notice": "",
        }
    except (HTTPException, OSError, ValueError, TypeError, KeyError, Problem, GatewayFailure) as exc:
        log_event("web", "incident_report.ai_draft_fallback", "WARNING", error_type=type(exc).__name__)
        base["notice"] = "AI 模型暂不可用，已自动回退为标准 7 步模板填充初稿，请系统 SRE 核对修改。"
        return base


def _rule_quality_review(report):
    """Deterministic 5-point quality check matching the Confluence 质量测评表单."""
    scenario = report.get("scenario", "")
    conclusion = report.get("conclusion", "")
    handling = report.get("handling", "")
    short_plan = format_plan_items_text(report.get("short_plan_items")) or report.get("short_plan", "")
    long_plan = format_plan_items_text(report.get("long_plan_items")) or report.get("long_plan", "")
    impact = report.get("impact_scope", "")
    timeline = report.get("timeline") or []
    analysis = report.get("analysis_path", "")
    combined_plans = f"{handling}\n{short_plan}\n{long_plan}"
    combined_impact = f"{scenario}\n{impact}"

    has_placeholder_sc = "待补充" in scenario or "待SRE补充" in scenario
    c1_answer = len(scenario.strip()) >= 15 and not has_placeholder_sc
    c1_passed = c1_answer
    c1_reason = (
        "场景描述完整，包含事件背景与异常现象。"
        if c1_passed
        else "场景描述偏简略或仍含待补充占位项，请明确发现时间、受影响系统与具体故障现象。"
    )
    c1_sug = "" if c1_passed else "补充发现时间、系统/模块名称、异常现象及初步业务表现。"

    has_no_impact = any(k in combined_impact for k in _NO_IMPACT_KEYWORDS)
    has_impact = any(k in combined_impact for k in _HAS_IMPACT_KEYWORDS)
    c2_answer = bool(has_impact and not has_no_impact)
    impact_clear = (
        len(impact.strip()) >= 8
        and "请系统 SRE 明确" not in impact
        and "待补充" not in impact
        and (has_no_impact or has_impact or len(impact.strip()) >= 18)
    )
    c2_passed = impact_clear
    c2_reason = (
        f"已明确业务影响评估（{'存在业务影响' if c2_answer else '无直接业务影响/影响受控'}），五、影响范围描述清晰。"
        if c2_passed
        else "五、影响范围未明确说明是否影响业务、受影响范围或持续时间。"
    )
    c2_sug = "" if c2_passed else "在「五、影响范围」中明确写明是否影响业务、涉及交易/批次延迟或具体时长。"

    step_lines = [l for l in re.split(r"[\r\n]+", handling) if l.strip()]
    c3_answer = (
        len(handling.strip()) >= 15
        and "请系统 SRE 补充" not in handling
        and "待补充" not in handling
        and (len(step_lines) >= 1)
    )
    c3_passed = c3_answer
    c3_reason = (
        f"三、处置方式已按步骤列出应急处置动作（共 {len(step_lines)} 条），逻辑清晰。"
        if c3_passed
        else "三、处置方式内容不足或仍为模板占位语，缺少可执行的应急处置步骤。"
    )
    c3_sug = "" if c3_passed else "按执行顺序列出关键止血与恢复步骤，明确每步操作对象和结果。"

    c4_answer = any(k in combined_plans for k in _RECOVERY_KEYWORDS)
    has_concrete_short = len(short_plan.strip()) >= 12 and "请系统 SRE" not in short_plan
    c4_passed = c4_answer or has_concrete_short
    c4_reason = (
        "处置方式或改进计划中已提供/规划一键恢复或自动化恢复方案。"
        if c4_answer
        else (
            "当前未提供现成一键恢复方案，但已在短期解决方案中给出具体措施（建议评估沉淀一键恢复脚本）。"
            if has_concrete_short
            else "未见一键恢复方案或具体短期措施。"
        )
    )
    c4_sug = "" if c4_answer else "建议在「三、处置方式」或「四、短期解决方案」中补充一键恢复脚本/预案落地计划。"

    c5_answer = any(k in combined_plans for k in _SERVICE_KEYWORDS)
    has_concrete_long = len(long_plan.strip()) >= 12 and "请系统 SRE" not in long_plan
    c5_passed = c5_answer or has_concrete_long
    c5_reason = (
        "改进计划中已覆盖自动化/工具化/监控校验等服务化能力建设。"
        if c5_answer
        else (
            "当前未见明确的服务化能力建设描述，但已填写长期解决方案（建议进一步明确平台化/自动化建设项）。"
            if has_concrete_long
            else "缺少长期解决方案及服务化/自动化能力规划。"
        )
    )
    c5_sug = "" if c5_answer else "建议在「四、长期解决方案」中补充监控校验、自动化编排或自服务工具建设项。"

    extra_issues = []
    if len(conclusion.strip()) < 10 or "请系统 SRE 核实" in conclusion:
        extra_issues.append("「二、结论」需明确确切根因，去除待核实占位说明")
    if not timeline:
        extra_issues.append("「六、事件发生过程」建议至少记录关键发现、处置与恢复时间点")
    if len(analysis.strip()) < 10 or "【待补充】" in analysis:
        extra_issues.append("「七、事件分析过程」建议补充从开始到发现有效线索的耗时及关键排查路径")

    items = [
        {"key": "scenario_clear", "index": 1, "label": QUALITY_CRITERIA[0][2], "answer": c1_answer, "passed": c1_passed, "reason": c1_reason, "suggestion": c1_sug},
        {"key": "business_impact", "index": 2, "label": QUALITY_CRITERIA[1][2], "answer": c2_answer, "passed": c2_passed, "reason": c2_reason, "suggestion": c2_sug},
        {"key": "steps_clear", "index": 3, "label": QUALITY_CRITERIA[2][2], "answer": c3_answer, "passed": c3_passed, "reason": c3_reason, "suggestion": c3_sug},
        {"key": "one_click_recovery", "index": 4, "label": QUALITY_CRITERIA[3][2], "answer": c4_answer, "passed": c4_passed, "reason": c4_reason, "suggestion": c4_sug},
        {"key": "service_capability", "index": 5, "label": QUALITY_CRITERIA[4][2], "answer": c5_answer, "passed": c5_passed, "reason": c5_reason, "suggestion": c5_sug},
    ]
    passed_count = sum(1 for it in items if it["passed"])
    overall_passed = passed_count == 5 and not extra_issues
    if overall_passed:
        summary = "对照 5 项质量测评表及 7 步报告结构复核通过，内容完整清晰，可提交 SRE 群体评审。"
    else:
        failed_labels = [f"{it['index']}.{it['label']}" for it in items if not it["passed"]]
        parts = []
        if failed_labels:
            parts.append(f"质检未达标项：{'、'.join(failed_labels)}")
        if extra_issues:
            parts.append("；".join(extra_issues))
        summary = "；".join(parts) + "。请修改完善后重新复核。"

    return {
        "status": "passed" if overall_passed else "failed",
        "passed": overall_passed,
        "score": passed_count,
        "max_score": 5,
        "checked_at": stamp(timezone.now()),
        "checked_by": "rule_engine",
        "model_label": "站内质量规则引擎",
        "summary": summary,
        "extra_issues": extra_issues,
        "items": items,
    }


def evaluate_report_quality(user, event, report, *, model_id=""):
    """Run AI quality audit against the 5-item 质量测评表单, falling back cleanly if no LLM."""
    fallback = _rule_quality_review(report)
    cfg = _resolve_llm(user, model_id, action="event_quality_review")
    if not cfg:
        return fallback

    system_prompt = (
        "你是金融科技 SRE 事件复盘质量评审专家。请严格对照以下 5 项《质量测评表单》和 7 步报告完整性，对事件报告进行质量复核：\n"
        "1. scenario_clear: 故障/应急场景表述是否清晰\n"
        "2. business_impact: 故障/应急场景是否影响业务（注意：answer=true 表示影响业务，answer=false 表示无业务影响；只要报告在五、影响范围中清晰界定了是否影响业务及范围，passed 即可为 true）\n"
        "3. steps_clear: 故障/应急步骤是否清晰\n"
        "4. one_click_recovery: 是否提供一键恢复方案（answer 表示当前是否已具备一键恢复方案；若已在处置或短期解决方案中明确方案/落地计划，passed 可为 true）\n"
        "5. service_capability: 是否提供服务化能力（answer 表示是否已具备服务化/自动化能力；若已在长期解决方案中明确规划，passed 可为 true）\n"
        "同时检查二、结论、六、事件发生过程（时间/人物/动作）、七、事件分析过程（排查路径及线索发现耗时）是否存在明显缺失或未填写的占位符。\n"
        "只输出合法 JSON 对象，格式如下：\n"
        '{"passed": true/false, "summary": "总体复核结论", "extra_issues": ["其他章节补充建议"], '
        '"items": [{"key": "scenario_clear", "answer": true, "passed": true, "reason": "...", "suggestion": "..."}, ...]}'
    )
    user_prompt = "请复核以下事件报告：\n\n" + _event_facts_text(event, report)
    try:
        parsed = _run_llm_json(cfg, system_prompt, user_prompt)
        raw_items = {
            row.get("key"): row
            for row in (parsed.get("items") or [])
            if isinstance(row, dict) and row.get("key")
        }
        items = []
        fb_by_key = {row["key"]: row for row in fallback["items"]}
        for key, idx, label in QUALITY_CRITERIA:
            src = raw_items.get(key) or fb_by_key[key]
            items.append({
                "key": key,
                "index": idx,
                "label": label,
                "answer": bool(src.get("answer", fb_by_key[key]["answer"])),
                "passed": bool(src.get("passed", fb_by_key[key]["passed"])),
                "reason": _clean_str(src.get("reason"), 400) or fb_by_key[key]["reason"],
                "suggestion": _clean_str(src.get("suggestion"), 400),
            })
        extra = [_clean_str(x, 300) for x in (parsed.get("extra_issues") or []) if _clean_str(x, 300)][:6]
        score = sum(1 for it in items if it["passed"])
        passed = bool(parsed.get("passed", score == 5 and not extra)) and score == 5
        label = model_selection.identity(cfg).get("model_label") or "AI 大模型"
        return {
            "status": "passed" if passed else "failed",
            "passed": passed,
            "score": score,
            "max_score": 5,
            "checked_at": stamp(timezone.now()),
            "checked_by": "ai",
            "model_label": label,
            "summary": _clean_str(parsed.get("summary"), 600) or fallback["summary"],
            "extra_issues": extra,
            "items": items,
        }
    except (HTTPException, OSError, ValueError, TypeError, KeyError, Problem, GatewayFailure) as exc:
        log_event("web", "incident_report.ai_review_fallback", "WARNING", error_type=type(exc).__name__)
        fallback["summary"] = "（AI 模型调用失败，已由站内质量规则引擎复核）" + fallback["summary"]
        return fallback


def _unbound_suggestions(items, saved):
    """Only a saved, unbound report row may carry a plan_index into a batch."""
    available = []
    for i, item in enumerate(items):
        if item.get("task_id") or item.get("jira_key"):
            continue
        matches = [n for n, row in enumerate(saved) if row.get("title") == item.get("title")]
        if matches:
            index = i if i in matches else matches[0]
            if saved[index].get("task_id") or saved[index].get("jira_key"):
                continue
            item = {**item, "plan_index": index}
        available.append(item)
    return available


def _tasks_from_structured_items(short_items, long_items, default_assignee, today):
    tasks = []
    for plan_type, items, default_days, default_prio in (
        ("short", short_items or [], 7, "high"),
        ("long", long_items or [], 30, "medium"),
    ):
        for item in items:
            title = _clean_str(item.get("title"), 200)
            if not title:
                continue
            sd = _safe_iso_date(item.get("start_date")) or today.isoformat()
            ed = _safe_iso_date(item.get("end_date") or item.get("due_date")) or (today + timedelta(days=default_days)).isoformat()
            if sd > ed:
                ed = sd
            tasks.append({
                "plan": plan_type,
                **({"plan_index": item["plan_index"]} if "plan_index" in item else {}),
                "title": title,
                "assignee": _clean_str(item.get("assignee"), 150) or default_assignee,
                "priority": item.get("priority") if item.get("priority") in ("urgent", "high", "medium", "low") else default_prio,
                "start_date": sd,
                "due_date": ed,
                "create_jira": True,
                "rationale": "来自短期解决方案" if plan_type == "short" else "来自长期解决方案",
            })
    return tasks[:16]


def extract_tasks_from_plans(
    user, event, case, *, short_plan="", long_plan="", short_plan_items=None, long_plan_items=None, model_id=""
):
    """Extract structured remediation tasks (title, assignee, start_date, due_date) for one-click Todo & Jira creation."""
    report = normalized_report(event, case)
    today = timezone.localdate()
    today_iso = today.isoformat()
    def_user, def_name = _default_owner_pair(event, case)

    s_items = (
        normalize_plan_items(
            short_plan_items,
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=(today + timedelta(days=7)).isoformat(),
            default_priority="high",
        )
        if short_plan_items is not None
        else (
            parse_plan_text_to_items(
                short_plan,
                default_assignee=def_user,
                default_assignee_name=def_name,
                default_start=today_iso,
                default_end=(today + timedelta(days=7)).isoformat(),
                default_priority="high",
            )
            if short_plan
            else report.get("short_plan_items") or []
        )
    )
    l_items = (
        normalize_plan_items(
            long_plan_items,
            default_assignee=def_user,
            default_assignee_name=def_name,
            default_start=today_iso,
            default_end=(today + timedelta(days=30)).isoformat(),
            default_priority="medium",
        )
        if long_plan_items is not None
        else (
            parse_plan_text_to_items(
                long_plan,
                default_assignee=def_user,
                default_assignee_name=def_name,
                default_start=today_iso,
                default_end=(today + timedelta(days=30)).isoformat(),
                default_priority="medium",
            )
            if long_plan
            else report.get("long_plan_items") or []
        )
    )

    s_items = _unbound_suggestions(s_items, report.get("short_plan_items") or [])
    l_items = _unbound_suggestions(l_items, report.get("long_plan_items") or [])
    structured_tasks = _tasks_from_structured_items(s_items, l_items, def_user, today)
    if not structured_tasks:
        return {"tasks": [], "generated_by": "template", "model_label": "",
                "notice": "没有待生成的计划项。已生成待办或已有 Jira 单号的事项会自动跳过。"}

    cfg = _resolve_llm(user, model_id, action="event_extract_tasks")
    if not cfg:
        return {
            "tasks": structured_tasks,
            "generated_by": "template",
            "model_label": "结构化方案直接映射",
            "notice": "已依据短期/长期解决方案中的跟进人、事项、开始时间与结束时间自动映射待办清单，确认后可一键创建待办并转 Jira。",
        }

    system_prompt = (
        "你是 SRE 整改任务规划专家。请将事件报告中「四、改进计划」的短期解决方案与长期解决方案整理为可直接转 Jira 的待办清单。\n"
        f"今天是 {today_iso}。保留原文已明确的跟进人、开始时间与结束时间；若未写明日期，短期建议 7 天内结束，长期建议 30 天内结束。\n"
        '每个事项最多输出一条，保留对应的 source 序号，不合并、不增加事项。'
        '只输出 {"tasks":[{"source":0,"title":"简洁明确的事项","assignee":"跟进人账号或姓名",'
        '"priority":"urgent|high|medium|low","start_date":"YYYY-MM-DD","due_date":"YYYY-MM-DD","rationale":"拆解依据"}]}'
    )
    sources = [{**task, "source": i} for i, task in enumerate(structured_tasks)]
    user_prompt = f"事件标题：{event.title}\n待生成事项：{json.dumps(sources, ensure_ascii=False)}"
    try:
        parsed = _run_llm_json(cfg, system_prompt, user_prompt)
        by_user, by_name = _people_lookup()
        suggestions = {}
        for row in (parsed.get("tasks") or [])[:len(structured_tasks)]:
            if not isinstance(row, dict):
                continue
            source = row.get("source")
            if type(source) is not int or not 0 <= source < len(structured_tasks) or source in suggestions:
                continue
            original = structured_tasks[source]
            title = _clean_str(row.get("title"), 180)
            if not title:
                continue
            # Retain explicit plan choices even when a model reorders its output,
            # omits a field or suggests a different person or date.
            saved = (report[original["plan"] + "_plan_items"][original["plan_index"]]
                     if "plan_index" in original else {})
            prio = saved.get("priority") or row.get("priority")
            if prio not in ("urgent", "high", "medium", "low"):
                prio = original["priority"]
            raw_who = _clean_str(row.get("assignee"), 150)
            who = saved.get("assignee") or (raw_who if raw_who in by_user else
                                           by_name[raw_who][0] if raw_who in by_name else original["assignee"])
            sd = saved.get("start_date") or _safe_iso_date(row.get("start_date")) or original["start_date"]
            ed = saved.get("end_date") or _safe_iso_date(row.get("due_date") or row.get("end_date")) or original["due_date"]
            if sd > ed:
                sd, ed = original["start_date"], original["due_date"]
            suggestions[source] = {
                **original, "title": title, "assignee": who, "priority": prio,
                "start_date": sd, "due_date": ed, "rationale": _clean_str(row.get("rationale"), 120),
            }
        out = [suggestions.get(i, original) for i, original in enumerate(structured_tasks)]
        label = model_selection.identity(cfg).get("model_label") or "AI 大模型"
        return {"tasks": out, "generated_by": "ai", "model_label": label, "notice": ""}
    except (HTTPException, OSError, ValueError, TypeError, KeyError, Problem, GatewayFailure) as exc:
        log_event("web", "incident_report.ai_tasks_fallback", "WARNING", error_type=type(exc).__name__)
        return {
            "tasks": structured_tasks,
            "generated_by": "template",
            "model_label": "结构化方案直接映射",
            "notice": "AI 模型调用失败，已按方案格式自动映射出建议待办，可核对后一键创建。",
        }


_PRIORITY_LABELS = {value: label for label, value in PRIORITIES.items()}
_PLAN_COLUMNS = ("序号", "事项", "跟进人", "开始时间", "结束时间", "优先级", "Jira 任务")


def _report_heading(event, case):
    code = event.incident.jira_key if event.incident_id and event.incident.jira_key else f"INC-{event.pk}"
    owner = owner_of(event, case)
    owner_name = (owner.first_name or owner.username) if owner else "未指派"
    occurred = timezone.localtime(event.occurred_at).strftime("%Y-%m-%d %H:%M") if event.occurred_at else "待补录"
    published = (timezone.localtime(case.report_published_at).strftime("%Y-%m-%d %H:%M")
                 if case and case.report_published_at else "未正式发布")
    return f"{code} · {event.title}", f"发生时间：{occurred} ｜ 事件负责人：{owner_name} ｜ 报告发布：{published}"


def _plan_cells(idx, item):
    return (
        str(idx),
        _clean_str(item.get("title"), 200),
        _clean_str(item.get("assignee_name") or item.get("assignee"), 80) or "待指派",
        _clean_str(item.get("start_date"), 20) or "—",
        _clean_str(item.get("end_date"), 20) or "—",
        _PRIORITY_LABELS.get(item.get("priority"), "—"),
        _clean_str(item.get("jira_key"), 100) or ("同步中…" if item.get("sync_state") == "queued" else "—"),
    )


def _md_plan_table(items, fallback_text):
    valid = [it for it in (items or []) if _clean_str(it.get("title"), 200)]
    if not valid:
        return [fallback_text or "（暂未填写）"]
    rows = ["| " + " | ".join(_PLAN_COLUMNS) + " |", "| :---: | --- | --- | :---: | :---: | :---: | --- |"]
    for idx, it in enumerate(valid, start=1):
        cells = [value.replace("|", "｜").replace("\n", " ") for value in _plan_cells(idx, it)]
        rows.append("| " + " | ".join(cells) + " |")
    return rows


def _parse_quality_answer(value):
    if value is True or value == "yes":
        return True
    if value is False or value == "no":
        return False
    if value == "na":
        return "na"
    raise Problem("质量测评选项仅支持 是、否 或 不涉及")


def _quality_item_passed(key, answer):
    if answer == "na":
        return True
    if key == "business_impact":
        return True
    return answer is True


def render_report_markdown(event, case):
    """Render Confluence-ready Markdown report matching the exact 质量测评表单 + 7-section layout."""
    report = normalized_report(event, case)
    qr = case.quality_review if (case and isinstance(case.quality_review, dict)) else {}
    gr = case.sre_group_review if (case and isinstance(case.sre_group_review, dict)) else {}
    title, metadata = _report_heading(event, case)

    lines = [
        f"# {title}",
        "",
        f"> {metadata}",
        "",
        "## 质量测评表单",
        "",
        "| 序号 | 测评项 | 是 | 否 | 不涉及 | 复核说明 |",
        "| :---: | --- | :---: | :---: | :---: | --- |",
    ]
    items_by_key = {row.get("key"): row for row in (qr.get("items") or []) if isinstance(row, dict)}
    for key, idx, label in QUALITY_CRITERIA:
        row = items_by_key.get(key)
        if row is None:
            yes_box, no_box, na_box, reason = "☐", "☐", "☐", "待 AI 质量复核"
        else:
            ans = row.get("answer")
            yes_box = "☑" if ans is True or ans == "yes" else "☐"
            no_box = "☑" if ans is False or ans == "no" else "☐"
            na_box = "☑" if ans == "na" else "☐"
            reason = str(row.get("reason") or "").replace("|", "｜").replace("\n", " ")
        lines.append(f"| {idx} | {label} | {yes_box} | {no_box} | {na_box} | {reason} |")

    lines.extend([
        "",
        "## 一、场景描述",
        "",
        report["scenario"] or "（暂未填写）",
        "",
        "## 二、结论",
        "",
        report["conclusion"] or "（暂未填写）",
        "",
        "## 三、处置方式",
        "",
        report["handling"] or "（暂未填写）",
        "",
        "## 四、改进计划",
        "",
        "### 4.1 短期解决方案",
        "",
        *_md_plan_table(report.get("short_plan_items"), report["short_plan"]),
        "",
        "### 4.2 长期解决方案",
        "",
        *_md_plan_table(report.get("long_plan_items"), report["long_plan"]),
        "",
        "## 五、影响范围",
        "",
        report["impact_scope"] or "（暂未填写）",
        "",
        "## 六、事件发生过程（只记录时间、人物、动作）",
        "",
    ])
    if report["timeline"]:
        lines.extend([
            "| 时间 | 人物 | 动作 |",
            "| --- | --- | --- |",
        ])
        for row in report["timeline"]:
            t = str(row.get("time") or "—").replace("|", "｜")
            a = str(row.get("actor") or "—").replace("|", "｜")
            act = str(row.get("action") or "—").replace("|", "｜").replace("\n", " ")
            lines.append(f"| {t} | {a} | {act} |")
    else:
        lines.append("（暂未记录）")

    lines.extend([
        "",
        "## 七、事件分析过程（排查路径）",
        "",
        report["analysis_path"] or "（暂未填写）",
    ])

    if gr.get("status") == "approved":
        participants = "、".join(gr.get("participants") or []) or gr.get("reviewer_name") or ""
        lines.extend([
            "",
            "---",
            f"**SRE 群体评审结论**：已通过（评审人：{gr.get('reviewer_name') or '—'}；参与评审：{participants}；意见：{gr.get('comment') or '同意输出事件报告'}）",
        ])
    return "\n".join(lines) + "\n"


def _add_docx_plan_table(doc, items, fallback_text):
    valid = [it for it in (items or []) if _clean_str(it.get("title"), 200)]
    if not valid:
        doc.add_paragraph(fallback_text or "（暂未填写）")
        return
    tbl = doc.add_table(rows=1, cols=len(_PLAN_COLUMNS))
    for cell, label in zip(tbl.rows[0].cells, _PLAN_COLUMNS):
        cell.text = label
    for idx, it in enumerate(valid, start=1):
        for cell, value in zip(tbl.add_row().cells, _plan_cells(idx, it)):
            cell.text = value


def render_report_docx(event, case):
    """Render clean Word (.docx) Incident Report."""
    report = normalized_report(event, case)
    qr = case.quality_review if (case and isinstance(case.quality_review, dict)) else {}
    gr = case.sre_group_review if (case and isinstance(case.sre_group_review, dict)) else {}
    title, metadata = _report_heading(event, case)

    doc = Document()
    doc.add_heading(title, level=0)
    doc.add_paragraph(metadata)

    doc.add_heading("质量测评表单", level=1)
    table = doc.add_table(rows=1, cols=4)
    hdr = table.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text, hdr[3].text = "序号", "测评项", "是 / 否 / 不涉及", "复核说明"
    items_by_key = {row.get("key"): row for row in (qr.get("items") or []) if isinstance(row, dict)}
    for key, idx, label in QUALITY_CRITERIA:
        row = items_by_key.get(key)
        cells = table.add_row().cells
        cells[0].text = str(idx)
        cells[1].text = label
        if row is None:
            cells[2].text = "☐ 是  ☐ 否  ☐ 不涉及"
            cells[3].text = "待复核"
        else:
            ans = row.get("answer")
            if ans == "na":
                cells[2].text = "☐ 是  ☐ 否  ☑ 不涉及"
            elif ans is True or ans == "yes":
                cells[2].text = "☑ 是  ☐ 否  ☐ 不涉及"
            else:
                cells[2].text = "☐ 是  ☑ 否  ☐ 不涉及"
            cells[3].text = str(row.get("reason") or "")

    for heading, body in (
        ("一、场景描述", report["scenario"]),
        ("二、结论", report["conclusion"]),
        ("三、处置方式", report["handling"]),
    ):
        doc.add_heading(heading, level=1)
        doc.add_paragraph(body or "（暂未填写）")

    doc.add_heading("四、改进计划", level=1)
    doc.add_heading("4.1 短期解决方案", level=2)
    _add_docx_plan_table(doc, report.get("short_plan_items"), report["short_plan"])
    doc.add_heading("4.2 长期解决方案", level=2)
    _add_docx_plan_table(doc, report.get("long_plan_items"), report["long_plan"])

    doc.add_heading("五、影响范围", level=1)
    doc.add_paragraph(report["impact_scope"] or "（暂未填写）")

    doc.add_heading("六、事件发生过程（只记录时间、人物、动作）", level=1)
    if report["timeline"]:
        t_tbl = doc.add_table(rows=1, cols=3)
        th = t_tbl.rows[0].cells
        th[0].text, th[1].text, th[2].text = "时间", "人物", "动作"
        for item in report["timeline"]:
            rc = t_tbl.add_row().cells
            rc[0].text = str(item.get("time") or "")
            rc[1].text = str(item.get("actor") or "")
            rc[2].text = str(item.get("action") or "")
    else:
        doc.add_paragraph("（暂未记录）")

    doc.add_heading("七、事件分析过程（排查路径）", level=1)
    doc.add_paragraph(report["analysis_path"] or "（暂未填写）")

    if gr.get("status") == "approved":
        doc.add_heading("SRE 群体评审结论", level=1)
        participants = "、".join(gr.get("participants") or []) or gr.get("reviewer_name") or ""
        doc.add_paragraph(
            f"评审结论：通过 | 评审人：{gr.get('reviewer_name') or '—'} | 参与评审：{participants} | 意见：{gr.get('comment') or '同意输出事件报告'}"
        )

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def auto_draft_new_incidents(incident_ids, user=None):
    """Best-effort post-commit AI drafting for freshly collected incidents (never blocks collection)."""
    if not incident_ids:
        return
    cfg = _resolve_llm(user, "", action="event_auto_draft")
    if not cfg:
        return
    for iid in list(dict.fromkeys(incident_ids))[:5]:
        try:
            event = (
                ProjectEvent.objects.filter(incident_id=iid)
                .select_related("incident__remediation", "project__reporter")
                .order_by("pk")
                .first()
            )
            if not event:
                continue
            case = getattr(event.incident, "remediation", None)
            if not case or case.version > 0 or (case.report_data or {}).get("generated_by") == "ai":
                continue
            draft = generate_report_draft(user, event, case)
            if draft.get("generated_by") == "ai":
                with transaction.atomic():
                    locked = EventRemediation.objects.select_for_update().filter(pk=case.pk, version=0).first()
                    if locked and (locked.report_data or {}).get("generated_by") != "ai":
                        locked.report_data = draft
                        locked.version += 1
                        locked.save(update_fields=["report_data", "version"])
        except Exception as exc:
            log_event("worker", "incident_report.auto_draft_error", "WARNING", error_type=type(exc).__name__)


def can_group_review_user(user, event, case):
    return can_manage(user, event, case) or user.effective_role in ("sre", "admin")


def invalidate_review(case):
    """A revised report needs fresh approvals. Retain the reviewers' decision history."""
    case.report_stage = "draft"
    case.report_published_at = None
    case.quality_review = {}
    if isinstance(case.report_data, dict):
        for field in ("sre_reviewed_by", "sre_reviewed_by_name", "sre_reviewed_at", "sre_review_note"):
            case.report_data.pop(field, None)
    group = case.sre_group_review or {}
    if group.get("status") == "approved":
        case.sre_group_review = {"history": group.get("history", [])}


# ==================== HTTP Endpoints ====================


def _reviewed_content(report):
    # Assigning an owner, dates, priority or a Jira key is follow-up tracking.
    # The ordered short/long measures and all other report sections are reviewed.
    return (
        *(report.get(key) for key in ("scenario", "conclusion", "handling", "impact_scope", "timeline", "analysis_path")),
        *(tuple((row["title"], row.get("task_id")) for row in report[key])
          for key in ("short_plan_items", "long_plan_items")),
    )


@endpoint("PATCH")
@transaction.atomic
def save_report(request, data, project_id, pk):
    """Save SRE edits to the 7-section incident report (syncs structured short/long plan items & text)."""
    event, case = source_and_case(project_id, pk, write=True)
    permit(can_manage(request.user, event, case))
    allowed = {
        "version", "scenario", "conclusion", "handling",
        "short_plan", "long_plan", "short_plan_items", "long_plan_items",
        "impact_scope", "timeline", "analysis_path", "quality_items",
    }
    require(data.keys() <= allowed, "存在不支持的事件报告字段")
    cur_version = case.version if case else 0
    require(type(data.get("version")) is int and data["version"] == cur_version,
            "事件报告已被其他人更新，请刷新核对后再保存", 409)

    case = case or new_case(event)
    report = normalized_report(event, case)
    original_content = _reviewed_content(report)
    bindings = {kind: {item["task_id"] for item in report[kind + "_items"] if item.get("task_id")}
                for kind in ("short_plan", "long_plan")}
    valid_task_ids = bindings["short_plan"] | bindings["long_plan"]

    for key, limit in (
        ("scenario", 4000),
        ("conclusion", 4000),
        ("handling", 6000),
        ("impact_scope", 3000),
        ("analysis_path", 4000),
    ):
        if key in data:
            report[key] = text_field(data, key, report.get(key, ""), limit)

    # Structured short_plan_items & long_plan_items take priority when supplied; preserve blank assignee/dates (idea-only).
    if "short_plan_items" in data:
        require(isinstance(data["short_plan_items"], list), "短期解决方案格式无效")
        require(len(data["short_plan_items"]) <= 30, "短期解决方案最多 30 项")
        for row in data["short_plan_items"]:
            if isinstance(row, dict):
                sd = _safe_iso_date(row.get("start_date"))
                ed = _safe_iso_date(row.get("end_date") or row.get("due_date"))
                require(not (sd and ed and sd > ed), "短期解决方案的结束时间不能早于开始时间")
        report["short_plan_items"] = normalize_plan_items(
            data["short_plan_items"],
            default_priority="high",
            valid_task_ids=valid_task_ids,
        )
        report["short_plan"] = format_plan_items_text(report["short_plan_items"])
    elif "short_plan" in data:
        revise_plan_text(report, "short_plan", text_field(data, "short_plan", limit=4000))

    if "long_plan_items" in data:
        require(isinstance(data["long_plan_items"], list), "长期解决方案格式无效")
        require(len(data["long_plan_items"]) <= 30, "长期解决方案最多 30 项")
        for row in data["long_plan_items"]:
            if isinstance(row, dict):
                sd = _safe_iso_date(row.get("start_date"))
                ed = _safe_iso_date(row.get("end_date") or row.get("due_date"))
                require(not (sd and ed and sd > ed), "长期解决方案的结束时间不能早于开始时间")
        report["long_plan_items"] = normalize_plan_items(
            data["long_plan_items"],
            default_priority="medium",
            valid_task_ids=valid_task_ids,
        )
        report["long_plan"] = format_plan_items_text(report["long_plan_items"])
    elif "long_plan" in data:
        revise_plan_text(report, "long_plan", text_field(data, "long_plan", limit=4000))

    for key, bound in bindings.items():
        links = [item["task_id"] for item in report[key + "_items"] if item.get("task_id")]
        require(len(set(links)) == len(links) and set(links) == bound,
                "已关联待办不可移除或重复绑定，请在整改待办中核对", 409)
    if "timeline" in data:
        require(isinstance(data["timeline"], list), "事件发生过程格式无效")
        report["timeline"] = _normalize_timeline(data["timeline"])

    case.short_plan = report["short_plan"]
    case.long_plan = report["long_plan"]
    case.report_data = report
    answers = {}
    if "quality_items" in data:
        require(isinstance(data["quality_items"], list), "质量测评格式无效")
        criteria = {key for key, _, _ in QUALITY_CRITERIA}
        for item in data["quality_items"]:
            require(isinstance(item, dict) and isinstance(item.get("key"), str), "质量测评项格式无效")
            key = item["key"]
            if key in criteria and "answer" in item:
                answers[key] = _parse_quality_answer(item["answer"])
    existing = {row["key"]: dict(row) for row in ((case.quality_review or {}).get("items") or [])
                if isinstance(row, dict) and isinstance(row.get("key"), str)}
    if original_content != _reviewed_content(report):
        invalidate_review(case)
        existing = {}

    if answers:
        qr = dict(case.quality_review or {})
        for key, answer in answers.items():
            entry = existing.setdefault(key, {"reason": "", "suggestion": ""})
            if entry.get("answer") != answer:
                entry["answer"] = answer
                entry["passed"] = _quality_item_passed(key, answer)
                if answer == "na" and "不涉及" not in (entry.get("reason") or ""):
                    entry["reason"] = (entry.get("reason") + "（人工改为不涉及）").strip("（）") if entry.get("reason") else "人工确认：不涉及"
                    entry["suggestion"] = ""
        qr["items"] = [{**existing[k], "key": k, "index": idx, "label": label}
                       for k, idx, label in QUALITY_CRITERIA if k in existing]
        if qr.get("checked_at") and len(qr["items"]) == len(QUALITY_CRITERIA):
            score = sum(1 for it in qr["items"] if it.get("passed"))
            na_count = sum(1 for it in qr["items"] if it.get("answer") == "na")
            qr["score"] = score
            qr["na_count"] = na_count
            qr["passed"] = score == len(QUALITY_CRITERIA)
            qr["status"] = "passed" if qr["passed"] else "failed"
            qr["manually_adjusted"] = True
            qr["adjusted_by"] = request.user.username
            qr["adjusted_by_name"] = request.user.first_name or request.user.username
            qr["adjusted_at"] = stamp(timezone.now())
        case.quality_review = qr

    case.version = cur_version + 1
    case.save()
    changed(case)
    audit(request.user, "report_save", case, after={"project_id": project_id, "stage": case.report_stage})
    return detail_json(request.user, event, case)


@endpoint("POST")
def ai_draft(request, data, project_id, pk):
    """Generate or regenerate v1 7-section incident report using AI (with template fallback)."""
    require(data.keys() <= {"version", "model_id"}, "存在不支持的参数")
    model_id = text_field(data, "model_id", limit=64) if "model_id" in data else ""

    event, case = source_and_case(project_id, pk, write=False)
    permit(can_manage(request.user, event, case))
    expected_version = data.get("version")
    cur_version = case.version if case else 0
    require(type(expected_version) is int and expected_version == cur_version,
            "事件资料已变更，请刷新后再生成初稿", 409)

    draft = generate_report_draft(request.user, event, case, model_id=model_id)

    with transaction.atomic():
        event, case = source_and_case(project_id, pk, write=True)
        permit(can_manage(request.user, event, case))
        actual_version = case.version if case else 0
        require(actual_version == expected_version, "事件资料已被其他人修改，请刷新后再生成", 409)
        case = case or new_case(event)
        previous = normalized_report(event, case)
        for field in ("short_plan", "long_plan"):
            # Regeneration must not detach tasks already sent to Jira.
            if getattr(case, field) or any(item.get("task_id") for item in previous[field + "_items"]):
                draft[field] = previous[field]
                draft[field + "_items"] = previous[field + "_items"]
        case.report_data = draft
        if not case.short_plan and draft.get("short_plan"):
            case.short_plan = draft["short_plan"]
        if not case.long_plan and draft.get("long_plan"):
            case.long_plan = draft["long_plan"]
        invalidate_review(case)
        case.version = actual_version + 1
        case.save()
        changed(case)
        audit(request.user, "report_ai_draft", case, after={
            "project_id": project_id, "generated_by": draft.get("generated_by"), "model_label": draft.get("model_label")
        })
        return detail_json(request.user, event, case)


@endpoint("POST")
def sre_approve(request, data, project_id, pk):
    """System SRE confirms manual review passed -> transitions to sre_approved (optionally auto-runs AI quality audit)."""
    require(data.keys() <= {"version", "note", "auto_ai_review", "model_id"}, "存在不支持的参数")
    note = text_field(data, "note", limit=500)
    auto_ai = boolean(data.get("auto_ai_review", True), "auto_ai_review")
    model_id = text_field(data, "model_id", limit=64) if "model_id" in data else ""

    with transaction.atomic():
        event, case = source_and_case(project_id, pk, write=True)
        permit(can_manage(request.user, event, case))
        cur_version = case.version if case else 0
        require(type(data.get("version")) is int and data["version"] == cur_version,
                "事件报告版本已变化，请刷新后再提交复核", 409)
        case = case or new_case(event)
        require(case.report_stage != "published", "正式报告有变化时，请先保存修改再重新复核")
        report = normalized_report(event, case)
        require(bool(report["scenario"].strip()), "请先填写「一、场景描述」后再提交人工复核")
        require(bool(report["handling"].strip()), "请先填写「三、处置方式」后再提交人工复核")
        report["sre_reviewed_by"] = request.user.username
        report["sre_reviewed_by_name"] = request.user.first_name or request.user.username
        report["sre_reviewed_at"] = stamp(timezone.now())
        report["sre_review_note"] = note
        case.short_plan = report["short_plan"]
        case.long_plan = report["long_plan"]
        case.report_data = report
        case.report_stage = "sre_approved"
        case.quality_review = {}
        case.version = cur_version + 1
        case.save()
        changed(case)
        audit(request.user, "report_sre_approve", case, after={"project_id": project_id, "note": note})
        approved_version = case.version

    if not auto_ai:
        event, case = source_and_case(project_id, pk, write=False)
        return detail_json(request.user, event, case)

    review_result = evaluate_report_quality(request.user, event, report, model_id=model_id)

    with transaction.atomic():
        event, case = source_and_case(project_id, pk, write=True)
        permit(can_manage(request.user, event, case))
        require(case and case.version == approved_version, "质检期间报告已被修改，请刷新核对", 409)
        case.quality_review = review_result
        # Non-blocking AI quality check: always advance to ai_checked so SRE can manually adjust or enter group review.
        case.report_stage = "ai_checked"
        case.version += 1
        case.save()
        changed(case)
        audit(request.user, "report_ai_review", case, after={
            "project_id": project_id, "passed": review_result["passed"], "score": review_result["score"]
        })
        return detail_json(request.user, event, case)


@endpoint("POST")
def ai_review(request, data, project_id, pk):
    """Run (or re-run) AI quality review against the 5-item 质量测评表单."""
    require(data.keys() <= {"version", "model_id"}, "存在不支持的参数")
    model_id = text_field(data, "model_id", limit=64) if "model_id" in data else ""

    event, case = source_and_case(project_id, pk, write=False)
    permit(can_manage(request.user, event, case))
    cur_version = case.version if case else 0
    require(type(data.get("version")) is int and data["version"] == cur_version,
            "事件报告已更新，请刷新后再执行 AI 复核", 409)
    report = normalized_report(event, case)
    require(case and case.report_stage != "published" and report.get("sre_reviewed_at"),
            "请先对当前报告完成人工复核")
    review_result = evaluate_report_quality(request.user, event, report, model_id=model_id)

    with transaction.atomic():
        event, case = source_and_case(project_id, pk, write=True)
        permit(can_manage(request.user, event, case))
        actual_version = case.version if case else 0
        require(case and actual_version == cur_version, "事件报告已被修改，请刷新后再复核", 409)
        case.report_data = report
        case.quality_review = review_result
        case.report_stage = "ai_checked"
        case.version = actual_version + 1
        case.save()
        changed(case)
        audit(request.user, "report_ai_review", case, after={
            "project_id": project_id, "passed": review_result["passed"], "score": review_result["score"]
        })
        return detail_json(request.user, event, case)


@endpoint("POST")
@transaction.atomic
def save_quality_review(request, data, project_id, pk):
    """Allow SRE to manually adjust the 5-item 质量测评表单 (是 / 否 / 不涉及) without blocking progress."""
    event, case = source_and_case(project_id, pk, write=True)
    permit(can_manage(request.user, event, case) or can_group_review_user(request.user, event, case))
    require(data.keys() <= {"version", "items", "summary"}, "存在不支持的质检调整参数")
    cur_version = case.version if case else 0
    if data.get("version") is not None:
        require(type(data["version"]) is int and data["version"] == cur_version,
                "事件报告版本已更新，请刷新后再调整质检表", 409)
    raw_items = data.get("items")
    require(isinstance(raw_items, list) and len(raw_items) > 0, "请提交质量测评项")

    case = case or new_case(event)
    report = normalized_report(event, case)
    qr = dict(case.quality_review or {})
    existing = {row["key"]: dict(row) for row in (qr.get("items") or []) if isinstance(row, dict) and row.get("key")}
    updates = {}
    criteria_keys = {k for k, _, _ in QUALITY_CRITERIA}
    for row in raw_items:
        require(isinstance(row, dict) and isinstance(row.get("key"), str), "质量测评项格式无效")
        key = row["key"]
        if key not in criteria_keys or "answer" not in row:
            continue
        ans = _parse_quality_answer(row["answer"])
        reason = _clean_str(row.get("reason"), 400) if "reason" in row else None
        updates[key] = (ans, reason)
    require(bool(updates), "未找到有效的质量测评调整项")

    now_iso = stamp(timezone.now())
    actor_name = request.user.first_name or request.user.username
    merged_items = []
    for key, idx, label in QUALITY_CRITERIA:
        base_item = dict(existing.get(key) or {"key": key, "index": idx, "label": label, "answer": True, "passed": True, "reason": "", "suggestion": ""})
        if key in updates:
            ans, custom_reason = updates[key]
            changed_ans = base_item.get("answer") != ans
            base_item["answer"] = ans
            base_item["passed"] = _quality_item_passed(key, ans)
            if custom_reason is not None:
                base_item["reason"] = custom_reason
            elif ans == "na":
                base_item["reason"] = "人工确认：不涉及"
                base_item["suggestion"] = ""
            elif changed_ans:
                label_txt = "是" if ans is True else "否"
                base_item["reason"] = f"人工调整为「{label_txt}」（{actor_name}）"
                if base_item["passed"]:
                    base_item["suggestion"] = ""
        base_item["key"] = key
        base_item["index"] = idx
        base_item["label"] = label
        merged_items.append(base_item)

    score = sum(1 for it in merged_items if it.get("passed"))
    na_count = sum(1 for it in merged_items if it.get("answer") == "na")
    all_ok = score == len(QUALITY_CRITERIA)
    custom_summary = _clean_str(data.get("summary"), 600) if "summary" in data else ""
    if custom_summary:
        summary = custom_summary
    elif all_ok:
        na_tip = f"（含不涉及 {na_count} 项）" if na_count else ""
        summary = f"经 {actor_name} 人工复核确认，质量测评表已达标（{score}/5{na_tip}），可进入 SRE 群体评审。"
    else:
        summary = f"经 {actor_name} 人工调整（当前达标 {score}/5，含不涉及 {na_count} 项）；质检不做强制阻断，可直接进入 SRE 群体评审。"

    qr.update({
        "status": "passed" if all_ok else "failed",
        "passed": all_ok,
        "score": score,
        "max_score": len(QUALITY_CRITERIA),
        "na_count": na_count,
        "checked_at": qr.get("checked_at") or now_iso,
        "checked_by": qr.get("checked_by") or "manual",
        "model_label": qr.get("model_label") or "人工质检确认",
        "manually_adjusted": True,
        "adjusted_by": request.user.username,
        "adjusted_by_name": actor_name,
        "adjusted_at": now_iso,
        "summary": summary,
        "extra_issues": [] if all_ok else (qr.get("extra_issues") or []),
        "items": merged_items,
    })
    case.quality_review = qr
    if case.report_stage != "published":
        if not report.get("sre_reviewed_at"):
            report["sre_reviewed_by"] = request.user.username
            report["sre_reviewed_by_name"] = actor_name
            report["sre_reviewed_at"] = now_iso
            case.report_data = report
        case.report_stage = "ai_checked"
    case.version = cur_version + 1
    case.save()
    changed(case)
    audit(request.user, "report_quality_override", case, after={
        "project_id": project_id, "score": score, "na_count": na_count, "passed": all_ok,
    })
    return detail_json(request.user, event, case)


@endpoint("POST")
@transaction.atomic
def group_review(request, data, project_id, pk):
    """SRE group review: approve -> publish formal Incident Report, or reject -> return to draft."""
    event, case = source_and_case(project_id, pk, write=True)
    permit(can_group_review_user(request.user, event, case))
    require(data.keys() <= {"version", "decision", "comment", "participants"}, "存在不支持的评审参数")
    cur_version = case.version if case else 0
    require(type(data.get("version")) is int and data["version"] == cur_version,
            "事件报告版本已更新，请刷新后再评审", 409)
    decision = choice(data, "decision", "", ("approve", "reject"))
    comment = text_field(data, "comment", limit=1000)
    raw_participants = data.get("participants", [])
    require(isinstance(raw_participants, list) and len(raw_participants) <= 30, "评审成员列表格式无效")
    participants = [_clean_str(p, 60) for p in raw_participants if _clean_str(p, 60)]

    require(case and case.report_stage == "ai_checked" and (case.report_data or {}).get("sre_reviewed_at"),
            "请先完成人工复核与质量测评，再进行群体评审")
    if decision != "approve":
        require(bool(comment.strip()), "退回修改时请填写评审修改意见")

    reviewer_name = request.user.first_name or request.user.username
    now = timezone.now()
    entry = {
        "decision": decision,
        "reviewer": request.user.username,
        "reviewer_name": reviewer_name,
        "reviewed_at": stamp(now),
        "participants": participants or [reviewer_name],
        "comment": comment or ("评审通过，同意输出正式事件报告" if decision == "approve" else ""),
    }
    prev = dict(case.sre_group_review or {})
    history = list(prev.get("history") or [])
    history.insert(0, entry)
    case.sre_group_review = {
        "status": "approved" if decision == "approve" else "rejected",
        **entry,
        "history": history[:20],
    }
    if decision == "approve":
        case.report_stage = "published"
        case.report_published_at = now
    else:
        invalidate_review(case)

    case.version = cur_version + 1
    case.save()
    changed(case)
    audit(request.user, "report_group_review", case, after={
        "project_id": project_id, "decision": decision, "stage": case.report_stage
    })
    return detail_json(request.user, event, case)


@endpoint("POST")
def ai_tasks(request, data, project_id, pk):
    """Extract suggested short/long remediation tasks (including assignee, start_date, due_date) from Section 4 plans."""
    require(data.keys() <= {"short_plan", "long_plan", "short_plan_items", "long_plan_items", "model_id"}, "存在不支持的参数")
    event, case = source_and_case(project_id, pk, write=False)
    permit(can_manage(request.user, event, case))
    short_plan = text_field(data, "short_plan", limit=4000) if "short_plan" in data else ""
    long_plan = text_field(data, "long_plan", limit=4000) if "long_plan" in data else ""
    short_items = data.get("short_plan_items") if isinstance(data.get("short_plan_items"), list) else None
    long_items = data.get("long_plan_items") if isinstance(data.get("long_plan_items"), list) else None
    model_id = text_field(data, "model_id", limit=64) if "model_id" in data else ""
    return extract_tasks_from_plans(
        request.user,
        event,
        case,
        short_plan=short_plan,
        long_plan=long_plan,
        short_plan_items=short_items,
        long_plan_items=long_items,
        model_id=model_id,
    )


def _lock_plan_assignees(items):
    # A Jira assignee can differ from the task owner. Lock both in stable order.
    names = {
        row["assignee"]
        for item in items if isinstance(item, dict)
        for row in (item, item.get("jira_options"))
        if isinstance(row, dict) and isinstance(row.get("assignee"), str) and row["assignee"]
    }
    if len(names) > 1:
        list(Person.objects.select_for_update().filter(username__in=names).order_by("pk").values_list("pk", flat=True))


def _plan_jira_payload(event, task, start, due):
    label = "短期解决方案" if task.plan == "short" else "长期解决方案"
    description = f"[{event.title} · {label}] {task.title}"
    if start or due:
        description += f"\n计划排期：{start.isoformat() if start else '未定'} ~ {due.isoformat() if due else '未定'}"
    return {
        "title": task.title, "description": description, "assignee": task.assignee.username,
        "start_date": stamp(start), "end_date": stamp(due), "transition": None,
        "_request_id": request_id.get(), "project_id": event.project_id,
    }


def _queue_plan_jira(user, event, task, start, due, data, gateway, source):
    payload = _plan_jira_payload(event, task, start, due)
    if gateway:
        # Older clients only confirmed task creation on the gateway path.
        if "jira_options" not in data:
            return "请在整改待办行点击「转 Jira」补填系统与建单选项"
        require(create_url_configured(), "生产 Jira 建单地址待配置，当前可预览填写")
        payload.update(event_create_fields(event, task.assignee.username, user, data["jira_options"], start, due))
    else:
        require("jira_options" not in data, "建单接口配置已变化，请刷新")
        if not direct_configured():
            return "直连 Jira 未配置，已保留整改待办"
    RemediationJira.objects.create(task=task, jira_gateway=gateway, payload=payload)
    audit(user, "jira_submit", task, after={"project_id": event.project_id, "source": source})
    return ""


@endpoint("POST")
@transaction.atomic
def create_plan_item_task(request, data, project_id, pk):
    """Create a single remediation task (+ Jira queue or manual Jira binding) from one Section 4 plan row."""
    from .remediation import task_view

    event, case = source_and_case(project_id, pk, write=True)
    permit(can_manage(request.user, event, case))
    require(data.keys() <= {"version", "plan", "index", "item", "create_jira", "jira_options"}, "存在不支持的参数")

    cur_version = case.version if case else 0
    if "jira_options" in data or data.get("version") is not None:
        require(
            type(data.get("version")) is int and data["version"] == cur_version,
            "事件报告已被其他人更新，请刷新核对后再生成待办",
            409,
        )

    plan = choice(data, "plan", "", ("short", "long"))
    raw_idx = data.get("index")
    if raw_idx is not None:
        require(type(raw_idx) is int and 0 <= raw_idx < 30, "事项索引无效")
    raw_item = data.get("item")
    require(isinstance(raw_item, dict), "整改事项数据无效")

    title = text_field(raw_item, "title", "", 200, True)
    raw_assignee = _clean_str(raw_item.get("assignee"), 150)
    require(bool(raw_assignee), "请先为该整改事项选择跟进人")
    if "jira_options" in data:
        _lock_plan_assignees([{"assignee": raw_assignee, "jira_options": data["jira_options"]}])
    target_person = assignee(request.user, raw_assignee, None)

    start_raw = _clean_str(raw_item.get("start_date"), 20)
    end_raw = _clean_str(raw_item.get("end_date") or raw_item.get("due_date"), 20)
    require(bool(start_raw), "请先为该整改事项选择开始时间")
    require(bool(end_raw), "请先为该整改事项选择结束时间")
    start = date_field(start_raw)
    due = date_field(end_raw)
    require(start is not None and due is not None, "开始时间或结束时间格式无效")
    require(start <= due, "结束时间不能早于开始时间")

    default_prio = "high" if plan == "short" else "medium"
    prio = choice(raw_item, "priority", default_prio, ("urgent", "high", "medium", "low"))
    manual_jira_key = text_field(raw_item, "jira_key", limit=100) if raw_item.get("jira_key") else ""
    want_jira = boolean(data.get("create_jira", True), "create_jira")
    if want_jira and not manual_jira_key and not gateway_enabled():
        require(type(data.get("version")) is int, "请提供当前整改版本")

    if case is None:
        case = new_case(event)
        case.save()
    report = normalized_report(event, case)
    items_key = "short_plan_items" if plan == "short" else "long_plan_items"
    text_key = "short_plan" if plan == "short" else "long_plan"
    items = list(report.get(items_key) or [])

    if raw_idx is None:
        matching = [i for i, item in enumerate(items) if item.get("title") == title]
        require(len(matching) <= 1, "存在同名整改事项，请先保存方案并指定事项", 409)
        if matching:
            raw_idx = matching[0]
    require(raw_idx is None or raw_idx <= len(items), "改进计划行已变化，请保存后再提交", 409)
    if raw_idx is not None and raw_idx < len(items):
        existing_tid = items[raw_idx].get("task_id")
        if existing_tid and case.tasks.filter(pk=existing_tid).exists():
            require(False, "该整改事项已生成待办，请勿重复生成")

        if cur_version and items[raw_idx].get("title") != title:
            raise Problem("改进计划行已变化，请先保存修改再生成待办", 409)
        if items[raw_idx].get("jira_key"):
            require(manual_jira_key == items[raw_idx]["jira_key"], "已有 Jira 单号，请先核对并保存修改", 409)
    else:
        require(len(items) < 30, "改进计划最多 30 项，请先核对")
    if manual_jira_key:
        require(
            not RemediationJira.objects.filter(jira_key=manual_jira_key).exists(),
            f"Jira 任务 {manual_jira_key} 已绑定到其他整改待办，请核对",
        )

    task = RemediationTask.objects.create(
        remediation=case,
        plan=plan,
        title=title,
        assignee=target_person,
        priority=prio,
        due_date=due,
        block_reason="",
        done=False,
    )
    audit(
        request.user,
        "create",
        task,
        after={
            **task_json(task),
            "remediation_id": case.pk,
            "project_id": project_id,
            "source": "report_plan_item",
            "start_date": start.isoformat(),
        },
    )

    gateway = gateway_enabled()
    jira_queued = False
    jira_bound = False
    jira_skipped_reason = ""
    if manual_jira_key:
        payload = _plan_jira_payload(event, task, start, due)
        payload["manual_bind"] = True
        payload["manual_gateway"] = gateway
        try:
            RemediationJira.objects.create(
                task=task,
                jira_gateway=False,
                state="synced",
                jira_key=manual_jira_key,
                jira_status="已绑定",
                payload=payload,
            )
        except IntegrityError as exc:
            raise Problem(f"Jira 任务 {manual_jira_key} 已绑定到其他整改待办，请核对", 409) from exc
        audit(
            request.user,
            "jira_bind",
            task,
            after={"project_id": project_id, "jira_key": manual_jira_key, "source": "report_plan_item"},
        )
        jira_bound = True
    elif want_jira:
        jira_skipped_reason = _queue_plan_jira(
            request.user, event, task, start, due, data, gateway, "report_plan_item"
        )
        jira_queued = not jira_skipped_reason

    updated_item = {
        "title": title,
        "assignee": target_person.username,
        "assignee_name": target_person.first_name or target_person.username,
        "start_date": start.isoformat(),
        "end_date": due.isoformat(),
        "priority": prio,
        "jira_key": manual_jira_key,
        "task_id": task.pk,
    }
    # Supplying dates, a Jira link or an assignee to an existing idea is tracking
    # work. Replacing the idea or appending a new one changes the reviewed text.
    if raw_idx is None or raw_idx >= len(items) or items[raw_idx].get("title") != title:
        invalidate_review(case)
        report = normalized_report(event, case)
    if raw_idx is not None and 0 <= raw_idx < len(items):
        items[raw_idx] = updated_item
    else:
        items.append(updated_item)

    report[items_key] = items
    report[text_key] = format_plan_items_text(items)
    setattr(case, text_key, report[text_key])
    case.report_data = report
    case.version = cur_version + 1
    case.save()
    changed(case)
    audit(
        request.user,
        "report_plan_item_task",
        case,
        after={"project_id": project_id, "plan": plan, "task_id": task.pk, "jira_key": manual_jira_key},
    )
    # Reload task with jira relation for response
    task = RemediationTask.objects.select_related("assignee", "jira").get(pk=task.pk)
    return {
        "task": task_view(request.user, task, True, event),
        "jira_queued": jira_queued,
        "jira_bound": jira_bound,
        "jira_skipped_reason": jira_skipped_reason,
        "jira_gateway": gateway,
        "jira_create_configured": create_url_configured() if gateway else direct_configured(),
        "detail": detail_json(request.user, event, case),
    }, 201


@endpoint("POST")
@transaction.atomic
def batch_tasks(request, data, project_id, pk):
    """Batch-create remediation tasks from structured plan items and optionally submit Jira jobs with start/end dates."""
    event, case = source_and_case(project_id, pk, write=True)
    permit(can_manage(request.user, event, case))
    require(data.keys() <= {"tasks", "version"}, "存在不支持的参数")
    raw_tasks = data.get("tasks")
    require(isinstance(raw_tasks, list) and 1 <= len(raw_tasks) <= 20, "请至少勾选 1 条待办（单次最多 20 条）")

    gateway = gateway_enabled()
    needs_version = any(isinstance(t, dict) and (
        "jira_options" in t or "plan_index" in t or (not gateway and t.get("create_jira"))
    ) for t in raw_tasks)
    current = case.version if case else 0
    if needs_version or "version" in data:
        require(type(data.get("version")) is int, "请提供当前整改版本")
        require(data["version"] == current, "整改待办已更新，请刷新核对后再提交", 409)
    if case is None:
        case = new_case(event)
        case.save()
    report = normalized_report(event, case)
    bound_plans = set()
    created_rows = []
    jira_queued = 0
    jira_skipped = []

    _lock_plan_assignees(raw_tasks)
    for idx, item in enumerate(raw_tasks, start=1):
        require(isinstance(item, dict), f"第 {idx} 条待办格式无效")
        plan = choice(item, "plan", "short", ("short", "long"))
        title = text_field(item, "title", "", 200, True)
        target_person = assignee(request.user, item.get("assignee"), None)
        prio = choice(item, "priority", "medium", ("urgent", "high", "medium", "low"))
        start = date_field(item.get("start_date")) if item.get("start_date") else None
        due = date_field(item.get("due_date") or item.get("end_date")) if (item.get("due_date") or item.get("end_date")) else None
        require(not (start and due and start > due), f"第 {idx} 条待办的结束时间不能早于开始时间")
        want_jira = boolean(item.get("create_jira", False), "create_jira")
        plan_rows = report[plan + "_plan_items"]
        index = item.get("plan_index")
        if index is None:
            # Older clients sent the original title without an index.
            matches = [n for n, row in enumerate(plan_rows) if row.get("title") == title]
            require(len(matches) < 2, "计划中有同名事项，请重新拆解核对", 409)
            index = matches[0] if matches else None
        if index is not None:
            require(type(index) is int and 0 <= index < len(plan_rows), "计划事项已变化，请重新拆解", 409)
            source = plan_rows[index]
            require(not source.get("task_id") and not source.get("jira_key"),
                    "计划事项已关联待办或工单，请刷新后再确认", 409)

        task = RemediationTask.objects.create(
            remediation=case,
            plan=plan,
            title=title,
            assignee=target_person,
            priority=prio,
            due_date=due,
            block_reason="",
            done=False,
        )
        context = {
            "remediation_id": case.pk,
            "project_id": project_id,
            "source": "ai_report_batch",
            **({"start_date": start.isoformat()} if start else {}),
        }
        audit(request.user, "create", task, after={**task_json(task), **context})
        created_rows.append(task)
        if index is not None:
            source["task_id"] = task.pk
            bound_plans.add(plan + "_plan")

        if want_jira:
            reason = _queue_plan_jira(request.user, event, task, start, due, item, gateway, "ai_report_batch")
            if reason:
                jira_skipped.append({"task_id": task.pk, "title": task.title, "reason": reason})
            else:
                jira_queued += 1

    case.version = current + 1
    if bound_plans:
        # A freshly collected incident may only have the generated JSON plan.
        # Publish its text to the legacy editor at the first binding.
        for key in bound_plans:
            setattr(case, key, report[key])
        case.report_data = report
        case.save(update_fields=["version", "report_data", *bound_plans])
    else:
        case.save(update_fields=["version"])
    changed(case)
    detail = detail_json(request.user, event, case)
    return {
        "created": len(created_rows),
        "jira_queued": jira_queued,
        "jira_skipped": jira_skipped,
        "jira_gateway": gateway,
        "jira_create_configured": detail["jira_create_configured"],
        "detail": detail,
    }, 201


@endpoint("GET")
def export_report(request, data, project_id, pk):
    """Export Confluence-ready Incident Report as Markdown or Word (.docx)."""
    event, case = source_and_case(project_id, pk, write=False)
    fmt = (request.GET.get("format") or "md").strip().lower()
    require(fmt in ("md", "docx"), "仅支持导出 md 或 docx 格式")
    code = event.incident.jira_key if event.incident_id and event.incident.jira_key else f"INC-{event.pk}"
    safe_code = re.sub(r"[^\w\-]+", "_", code)[:60]
    if fmt == "docx":
        content = render_report_docx(event, case)
        return HttpResponse(
            content,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": content_disposition_header(True, f"事件报告-{safe_code}.docx")},
        )
    content = render_report_markdown(event, case).encode("utf-8")
    return HttpResponse(
        content,
        content_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": content_disposition_header(True, f"事件报告-{safe_code}.md")},
    )
