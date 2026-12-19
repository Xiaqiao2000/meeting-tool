"""Unified read-only tool catalog, strict argument validation, and DB executors for the AI assistant.

All object resolution, permission checks, counts, and citation routes stay strictly in this process.
Models may never supply raw URLs, SQL, arbitrary DB IDs, or perform any write/notification action.
"""
from datetime import date
from functools import partial
import re

from django.db.models import Q
from django.utils import timezone

from . import (
    assistant,
    assistant_entities as entities,
    assistant_knowledge as knowledge,
    assistant_navigation as nav,
    assistant_reports,
    assistant_workload,
    meetings as meetings_mod,
    writing_sources,
    writing_templates,
)
from .http import Problem, local_date_bounds
from .models import Meeting, MinutesRevision, Person, Project
from .notes import note_rows
from .read import meeting_detail
from .summaries import can_write_summary
from .writing_layout import delivery_line

VALID_PERIODS = frozenset({"today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"})
VALID_SUMMARY_PERIODS = frozenset({"day", "week", "month", "custom"})
VALID_TASK_STATUSES = frozenset({"all", "pending", "done", "overdue", "blocked", "due_soon"})
VALID_TASK_SCOPES = frozenset({"mine", "project", "all", "person"})
VALID_TASK_KINDS = frozenset({"all", "todo", "remediation"})
VALID_DATE_BY = frozenset({"", "period", "due", "created", "completed", "unscheduled"})
VALID_ARCHIVED = frozenset({"active", "archived", "all"})
VALID_MEETING_STATUSES = frozenset({"all", "draft", "live", "locked", "ended"})
VALID_MEETING_KINDS = frozenset({"all", "week", "month"})
VALID_EDITIONS = frozenset({"execution", "km"})
VALID_REPORTS = frozenset({"risks", "weekly", "load", "stale", "repeated", "handover", "previous", "remediation"})
VALID_DRAFT_KINDS = frozenset({"summary", "todo"})
VALID_FEATURES = frozenset(topic for topic, _ in nav.TOPICS) | {"使用手册"}
VALID_NOTE_CATEGORIES = frozenset(assistant.NOTE_CATEGORY_LABELS.keys())
PAGE_BRIEFS = {"workbench": "今日简报", "project": "项目进展", "analytics": "风险分析", "agenda": "会前看点"}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_COMPARE_PREVIOUS = {
    "type": "boolean",
    "description": "若需保留本轮之前查询的总计与当前子集进行对比，传 true。只看筛选结果时省略。",
}

TOOL_SPECS = {
    "get_personal_work_summary_material": {
        "label": "个人工作总结素材",
        "stage": "正在读取你的周期工作记录与总结素材…",
        "description": (
            "读取当前登录用户本人在指定日期范围（今日、昨日、本周、上周、本月或自定义起止日）的工作记录与个人工作总结素材"
            "（复用工作总结同源取数口径，不读私密草稿、不自动保存）。用于「帮我生成今日/本周工作总结」「只留已完成」等请求，"
            "精简或筛选时沿用上次周期，仅据本次返回的事项撰写，正文和结尾均不再提被排除的内容。页面入口请用 open_guide。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "compare_with_previous": _COMPARE_PREVIOUS,
                "period": {
                    "type": "string",
                    "enum": ["day", "week", "month", "custom"],
                    "description": "总结周期类型，日报为 day，周报为 week，月报为 month，自定义区间为 custom。",
                },
                "date_range": {
                    "type": "string",
                    "enum": ["today", "yesterday", "week", "last_week", "month", "last_month"],
                    "description": "快捷日期范围，例如 today（今天）、yesterday（昨天）、week（本周）。",
                },
                "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD（可选）。"},
                "end_date": {"type": "string", "description": "结束日期 YYYY-MM-DD（可选）。"},
                "status_filter": {
                    "type": "string",
                    "enum": ["all", "done", "pending"],
                    "description": "状态过滤：all 全部，done 仅保留已完成，pending 仅保留未完成。",
                },
            },
            "additionalProperties": False,
        },
    },
    "get_page_brief": {
        "label": "页面简报",
        "stage": "正在核对页面简报的来源…",
        "description": (
            "按页面口径读取 workbench 本人今日简报、project 当前项目进展、analytics 项目风险分析或 agenda 当前会议会前看点。"
            "追问原简报时传相同 scene 和 use_previous=true，不切换到新页面。只根据记录提炼要点，"
            "count 是简报份数，精确统计在站内单独展示。会前议题不能视作已作出的决议。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scene": {"type": "string", "enum": list(PAGE_BRIEFS)},
                "use_previous": {"type": "boolean"},
            },
            "required": ["scene"],
            "additionalProperties": False,
        },
    },
    "query_tasks": {
        "label": "查询待办与整改",
        "stage": "正在查阅任务与整改清单…",
        "description": (
            "查询普通待办与事件整改。查全部项目逾期任务只需 scope=all、status=overdue 一次。"
            "stats 为本次筛选命中的完整统计，含按状态、类别及各类逾期计数，详情列按紧急/逾期/阻塞优先排序的前 5 项。"
            "单次查询拿到 stats 与代表事项后即可直接整理回答，不要为逐条枚举全量明细而按状态、类别或日期段反复拆分调用。"
            "仅对比指定项目时每个项目各查一次。"
            "person 需指定 assignee_name，project 需指定 project_name 或 use_current_project。"
            "只传筛选条件时沿用上次任务范围，传空对象重查上次任务。改查全站须指定 scope=all。引用不明确时先澄清。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "compare_with_previous": _COMPARE_PREVIOUS,
                "scope": {"type": "string", "enum": ["mine", "project", "all", "person"]},
                "assignee_name": {"type": "string", "description": "指定经办人姓名或账号（查本人时用 scope=mine，不要填他人）。"},
                "project_name": {"type": "string", "description": "指定单个项目名称（不要把两个项目拼在一起）。"},
                "use_current_project": {"type": "boolean", "description": "是否查询当前页面所在项目。"},
                "status": {"type": "string", "enum": ["all", "pending", "done", "overdue", "blocked", "due_soon"]},
                "statuses": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["pending", "done", "overdue", "blocked", "due_soon"]},
                },
                "either": {"type": "boolean", "description": "多状态间是否按“或”合并（默认“且”）。"},
                "kind": {"type": "string", "enum": ["all", "todo", "remediation"]},
                "period": {"type": "string", "enum": ["today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"]},
                "date_by": {"type": "string", "enum": ["", "period", "due", "created", "completed", "unscheduled"]},
                "date_from": {"type": "string", "description": "起始日期 YYYY-MM-DD。"},
                "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD。"},
                "archived": {"type": "string", "enum": ["active", "archived", "all"]},
            },
            "additionalProperties": False,
        },
    },
    "get_task_detail": {
        "label": "查看待办详情",
        "stage": "正在查看待办详情…",
        "description": "仅在用户追问某项具体任务时，按最近任务列表的序号（从 1 开始）查看详情。汇总统计无需逐项读取。",
        "parameters": {
            "type": "object",
            "properties": {
                "ref_index": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["ref_index"],
            "additionalProperties": False,
        },
    },
    "query_projects": {
        "label": "查询项目总览",
        "stage": "正在汇总项目进展…",
        "description": (
            "按项目列出全站或我参与的项目、进展与风险。stats.matched_total 是匹配项目数，stats.tasks 是筛选后的任务统计。"
            "仅查跨项目任务清单或数量用 query_tasks。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "involved"]},
                "status": {"type": "string", "enum": ["all", "overdue", "blocked", "pending"]},
                "archived": {"type": "string", "enum": ["active", "archived", "all"]},
                "period": {"type": "string", "enum": ["today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"]},
                "with_summary": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    "get_project_brief": {
        "label": "查看项目进展",
        "stage": "正在查看项目进展与风险…",
        "description": "用户明确查看某个项目时，读取该项目的完成度、汇报人、最近项目总结、风险和重点待办。项目总览无需逐个补查。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "description": "指定单个项目名称。"},
                "use_current_project": {"type": "boolean"},
                "ref_index": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "additionalProperties": False,
        },
    },
    "search_notes": {
        "label": "检索经验知识库",
        "stage": "正在检索相关经验…",
        "description": (
            "按关键词、项目、时间段或筛选条件检索经验知识库与项目留言板文章列表。"
            "涉及多个相近主题词时，优先在同一步并行发起最多 3 个简短核心词（如 2 字词）检索，避免分多轮逐词试探耗尽步数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "检索关键词（可选）。"},
                "project_name": {"type": "string"},
                "use_current_project": {"type": "boolean"},
                "period": {"type": "string", "enum": ["today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"]},
                "updated": {"type": "boolean", "description": "是否按最后更新时间筛选（默认按首次发布时间）。"},
                "mine": {"type": "boolean"},
                "favorite": {"type": "boolean"},
                "pinned": {"type": "boolean"},
                "category": {"type": "string"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50,
                         "description": "只传 page 即可在上一次经验检索的原范围内翻页。"},
            },
            "additionalProperties": False,
        },
    },
    "read_notes": {
        "label": "读取经验原文与关联事件",
        "stage": "正在读取经验原文与关联事件记录…",
        "description": (
            "按原列表序号或标题读取经验，追问时省略选择参数可沿用已选文章。每篇一次返回正文、关联事件实际处理过程、背景和未完成工作。"
            "问当时如何解决用 handling。处置仅以实际处理记录为据，缺失时明确说明。正文建议、事件原因和未完工作数量均不能证明故障是否解决。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ref_indices": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1, "maximum": 10},
                    "description": "要读取的经验序号列表（从 1 开始，对应原始列表顺序），如 [1] 或 [1, 2]。",
                },
                "short_title": {"type": "string", "description": "经验标题或简称（如“网关排障”）。"},
                "all_listed": {"type": "boolean", "description": "读取当前已检索列表中的全部经验（最多 5 篇）。"},
                "focus": {
                    "type": "string", "enum": ["overview", "handling", "body", "pending"],
                    "description": "回答重点。overview 综合概括，handling 实际处置，body 经验正文，pending 关联未完成工作。",
                },
            },
            "additionalProperties": False,
        },
    },
    "query_meetings": {
        "label": "查询会议列表",
        "stage": "正在查阅会议列表…",
        "description": "查询指定时间段、状态或类型的会议列表。",
        "parameters": {
            "type": "object",
            "properties": {
                "period": {"type": "string", "enum": ["today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"]},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
                "status": {"type": "string", "enum": ["all", "draft", "live", "locked", "ended"]},
                "kind": {"type": "string", "enum": sorted(VALID_MEETING_KINDS)},
            },
            "additionalProperties": False,
        },
    },
    "get_meeting_detail": {
        "label": "查看会议议程与纪要",
        "stage": "正在查阅会议议程与指定版次纪要…",
        "description": "查看指定会议的议程、结论以及指定版式（execution/km）和修订号（revision）的纪要内容，不会擅自跳到新版。",
        "parameters": {
            "type": "object",
            "properties": {
                "meeting_title": {"type": "string"},
                "ref_index": {"type": "integer", "minimum": 1, "maximum": 20},
                "use_current_meeting": {"type": "boolean"},
                "edition": {"type": "string", "enum": ["execution", "km"]},
                "revision": {"type": "integer", "minimum": 1, "maximum": 999},
            },
            "additionalProperties": False,
        },
    },
    "query_events_milestones": {
        "label": "查询事件与里程碑",
        "stage": "正在查阅生产事件与里程碑…",
        "description": "查询生产事件或项目里程碑清单。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["events", "milestones"]},
                "project_name": {"type": "string"},
                "use_current_project": {"type": "boolean"},
                "period": {"type": "string", "enum": ["today", "yesterday", "week", "last_week", "month", "last_month", "recent", "all"]},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
    },
    "get_ops_report": {
        "label": "查看运行分析报表",
        "stage": "正在整理运行分析数据…",
        "description": "查询重点关注项目（risks）、本周会议汇报材料（weekly）、成员待办负荷（load）、14天未更新项目（stale）、重复故障（repeated）、项目交接材料（handover）、逾期整改任务（remediation）或上周会议未完成结论（previous）。仅 weekly、remediation 支持本人筛选，只有这两类及 handover 支持指定项目。",
        "parameters": {
            "type": "object",
            "properties": {
                "report_type": {"type": "string", "enum": sorted(VALID_REPORTS)},
                "project_name": {"type": "string"},
                "use_current_project": {"type": "boolean"},
                "mine": {"type": "boolean"},
            },
            "required": ["report_type"],
            "additionalProperties": False,
        },
    },
    "search_site": {
        "label": "全站综合检索",
        "stage": "正在检索全站记录…",
        "description": "在项目、留言板、待办、会议、事件和使用手册中进行综合关键词检索。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
            },
            "required": ["keyword"],
            "additionalProperties": False,
        },
    },
    "open_guide": {
        "label": "功能入口指引",
        "stage": "正在定位功能入口…",
        "description": "查询功能入口或操作步骤，操作方法可用 feature=使用手册 匹配原问对应章节。不得用于需要直接查数生成内容的请求。",
        "parameters": {
            "type": "object",
            "properties": {
                "feature": {"type": "string", "enum": sorted(VALID_FEATURES)},
            },
            "required": ["feature"],
            "additionalProperties": False,
        },
    },
    "prepare_draft": {
        "label": "整理只读草稿",
        "stage": "正在基于已核实记录整理草稿…",
        "description": "基于已核实的站内项目或经验记录生成周会发言草稿（summary）或待办建议草稿（todo），仅返回结构化只读草稿卡片，绝不写入数据库。",
        "parameters": {
            "type": "object",
            "properties": {
                "draft_kind": {"type": "string", "enum": ["summary", "todo"]},
                "project_name": {"type": "string"},
                "use_current_project": {"type": "boolean"},
                "note_ref_index": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["draft_kind"],
            "additionalProperties": False,
        },
    },
}

# Map legacy short tool names onto canonical tools + default fixed args so existing rules/tests stay compatible.
LEGACY_TOOL_MAP = {
    "personal_summary": ("get_personal_work_summary_material", {}),
    "tasks": ("query_tasks", {}),
    "mine": ("query_tasks", {"scope": "mine"}),
    "task": ("get_task_detail", {}),
    "projects": ("query_projects", {"scope": "all"}),
    "involved": ("query_projects", {"scope": "involved"}),
    "project": ("get_project_brief", {}),
    "notes": ("search_notes", {}),
    "note": ("read_notes", {}),
    "related": ("read_notes", {"focus": "pending"}),
    "meetings": ("query_meetings", {}),
    "meeting": ("get_meeting_detail", {}),
    "events": ("query_events_milestones", {"kind": "events"}),
    "milestones": ("query_events_milestones", {"kind": "milestones"}),
    "risks": ("get_ops_report", {"report_type": "risks"}),
    "weekly": ("get_ops_report", {"report_type": "weekly"}),
    "load": ("get_ops_report", {"report_type": "load"}),
    "stale": ("get_ops_report", {"report_type": "stale"}),
    "repeated": ("get_ops_report", {"report_type": "repeated"}),
    "handover": ("get_ops_report", {"report_type": "handover"}),
    "previous": ("get_ops_report", {"report_type": "previous"}),
    "remediation": ("get_ops_report", {"report_type": "remediation"}),
    "search": ("search_site", {}),
    "guide": ("open_guide", {}),
    "summary": ("prepare_draft", {"draft_kind": "summary"}),
    "todo_draft": ("prepare_draft", {"draft_kind": "todo"}),
}


def openai_tools():
    """Return OpenAI Chat Completions compatible tools schema list."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        }
        for name, spec in TOOL_SPECS.items()
    ]


def tool_catalog_summary():
    """Compact tool directory for JSON fallback prompt & rules admin UI."""
    return [
        {"name": name, "label": spec["label"], "description": spec["description"], "parameters": spec["parameters"]}
        for name, spec in TOOL_SPECS.items()
    ]


def _parse_iso_date(val):
    if not isinstance(val, str) or not DATE_RE.match(val.strip()):
        return None
    try:
        return date.fromisoformat(val.strip())
    except ValueError:
        return None


def _period_to_bounds(period_code, today):
    if not period_code or period_code == "all":
        return None
    label = knowledge.PERIODS.get(period_code)
    if not label:
        return None
    return assistant_workload.bounds(label, today)


def _clean_str(val, *, max_len=100):
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    if len(cleaned) > max_len:
        return None
    if "\x00" in cleaned:
        return None
    if assistant.sanitize_text(cleaned) != cleaned:
        return None
    return cleaned


def normalize_legacy_plan(plan):
    """Map known aliases, preserving unknown arguments so validation can reject them."""
    raw_tool = plan.get("tool")
    if not isinstance(raw_tool, str):
        return "", {}
    raw_tool = raw_tool.strip()
    canonical, defaults = LEGACY_TOOL_MAP.get(raw_tool, (raw_tool, {}))
    args = dict(defaults)
    aliases = {}
    if raw_tool in ("tasks", "mine"):
        aliases = {"assignee": "assignee_name", "keyword": "project_name"}
    elif raw_tool in ("task", "project", "meeting"):
        aliases = {"index": "ref_index"}
        if raw_tool != "task":
            aliases["keyword"] = "meeting_title" if raw_tool == "meeting" else "project_name"
    elif raw_tool in ("note", "related"):
        aliases = {"index": "ref_indices", "keyword": "short_title"}
    elif raw_tool in ("events", "milestones", "weekly", "handover", "remediation"):
        aliases = {"keyword": "project_name"}
    elif raw_tool in ("summary", "todo_draft"):
        aliases = {"keyword": "project_name", "index": "note_ref_index"}

    for key, value in plan.items():
        if key == "tool":
            continue
        target = aliases.get(key, key)
        if target == "ref_indices" and key == "index":
            value = [value]
        if target in args and args[target] != value:
            return canonical, {"conflicting_arguments": target}
        args[target] = value
    if raw_tool == "tasks" and "assignee_name" in args:
        args.setdefault("scope", "person")
    return canonical, args


def validate_tool_call(raw_name, raw_args):
    """Validate and normalize a single tool call. Returns (canonical_name, clean_args, error_msg)."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        return "", {}, "缺少工具名称"
    name = raw_name.strip()
    if not isinstance(raw_args, dict):
        return "", {}, "工具参数必须是 JSON 对象"

    if name in LEGACY_TOOL_MAP:
        if "tool" in raw_args:
            return name, {}, "工具参数不能覆盖工具名"
        name, raw_args = normalize_legacy_plan({"tool": name, **raw_args})

    if name not in TOOL_SPECS:
        return "", {}, f"不允许调用未知工具「{raw_name}」"

    # Previously saved rules and signed turns used two booleans. Preserve the
    # requested emphasis without letting either suppress verified evidence.
    if name == "read_notes":
        raw_args = dict(raw_args)
        include = raw_args.pop("include_related", True)
        pending = raw_args.pop("focus_related_only", False)
        if not isinstance(include, bool) or not isinstance(pending, bool):
            return name, {}, "旧版经验阅读参数应为布尔值"
        if pending or not include:
            raw_args.setdefault("focus", "pending" if pending else "body")

    spec = TOOL_SPECS[name]["parameters"]
    allowed_keys = set(spec.get("properties", {}).keys())
    extra = set(raw_args.keys()) - allowed_keys
    if extra:
        return name, {}, f"工具「{name}」包含不支持的参数：{', '.join(sorted(extra))}"

    clean = {}
    for key, val in raw_args.items():
        if key == "keyword" and name == "search_notes" and val == "":
            continue
        prop = spec["properties"][key]
        ptype = prop.get("type")
        if ptype == "boolean":
            if not isinstance(val, bool):
                return name, {}, f"参数 {key} 应为布尔值"
            clean[key] = val
        elif ptype == "integer":
            if type(val) is not int:
                return name, {}, f"参数 {key} 应为整数"
            if "minimum" in prop and val < prop["minimum"]:
                return name, {}, f"参数 {key} 超出最小范围"
            if "maximum" in prop and val > prop["maximum"]:
                return name, {}, f"参数 {key} 超出最大范围"
            clean[key] = val
        elif ptype == "string":
            s = _clean_str(val, max_len=120)
            if s is None or (not s and key != "date_by"):
                return name, {}, f"参数 {key} 格式无效或包含敏感信息"
            if "enum" in prop and s not in prop["enum"]:
                return name, {}, f"参数 {key} 取值「{s}」不在允许范围内"
            if key in ("start_date", "end_date", "date_from", "date_to"):
                if _parse_iso_date(s) in (None, date.max):
                    return name, {}, f"参数 {key} 需为 YYYY-MM-DD 日期格式"
            if key in ("project_name", "assignee_name", "meeting_title", "short_title") and not re.search(r"\w", s):
                return name, {}, f"请明确指定 {key}"
            if key == "category" and s not in VALID_NOTE_CATEGORIES:
                # Also accept Chinese label
                matched = next((code for code, lbl in assistant.NOTE_CATEGORY_LABELS.items() if lbl == s), "")
                if not matched:
                    return name, {}, f"未知的经验分类「{s}」"
                s = matched
            clean[key] = s
        elif ptype == "array":
            if not isinstance(val, list) or not 1 <= len(val) <= 10:
                return name, {}, f"参数 {key} 应为包含 1 至 10 项的列表"
            item_spec = prop.get("items", {})
            items_out = []
            for el in val:
                if item_spec.get("type") == "integer":
                    if type(el) is not int:
                        return name, {}, f"参数 {key} 列表项应为整数"
                    if ("minimum" in item_spec and el < item_spec["minimum"]) or (
                        "maximum" in item_spec and el > item_spec["maximum"]
                    ):
                        return name, {}, f"参数 {key} 序号超出范围"
                    if el not in items_out:
                        items_out.append(el)
                elif item_spec.get("type") == "string":
                    s = _clean_str(el, max_len=40)
                    if s is None:
                        return name, {}, f"参数 {key} 列表项格式无效"
                    if "enum" in item_spec and s not in item_spec["enum"]:
                        return name, {}, f"参数 {key} 取值「{s}」无效"
                    if s not in items_out:
                        items_out.append(s)
            if items_out:
                clean[key] = items_out

    for req_key in spec.get("required", []):
        if req_key not in clean:
            return name, {}, f"工具「{name}」缺少必填参数 {req_key}"

    selectors = {
        "read_notes": ("short_title", "ref_indices", "all_listed"),
        "prepare_draft": ("project_name", "use_current_project", "note_ref_index"),
        "get_project_brief": ("project_name", "use_current_project", "ref_index"),
        "get_meeting_detail": ("meeting_title", "use_current_meeting", "ref_index"),
    }
    if sum(bool(clean.get(k)) for k in selectors.get(name, ("project_name", "use_current_project"))) > 1:
        return name, {}, "请只指定一种对象定位方式"
    if name == "query_tasks":
        statuses = set(clean.get("statuses", ())) | {clean.get("status", "all")}
        statuses.discard("all")
        if "done" in statuses and len(statuses) > 1 and not clean.get("either"):
            return name, {}, "已完成和未完成条件不能同时满足，请分别查询或按“或”合并"
    if name == "get_ops_report":
        if (clean.get("project_name") or clean.get("use_current_project")) and clean["report_type"] not in ("weekly", "handover", "remediation"):
            return name, {}, "该报表不支持限定项目，请改用项目查询"
        if clean.get("mine") and clean["report_type"] not in ("weekly", "remediation"):
            return name, {}, "该报表不支持仅查本人，请改用个人查询"

    # Validate date ordering if both bounds are provided.
    for left_k, right_k in (("start_date", "end_date"), ("date_from", "date_to")):
        if left_k in clean and right_k in clean:
            if _parse_iso_date(clean[left_k]) > _parse_iso_date(clean[right_k]):
                return name, {}, "开始日期不能晚于结束日期"

    return name, clean, ""


def build_draft_payload(
    *,
    draft_kind,
    title,
    project,
    user,
    progress_text="",
    risk_text="",
    plans_text="",
    advice_text="",
    headline="",
    top_pending=None,
    note=None,
):
    """Single source of truth for draft display text AND structured pre-fill fields.

    Ensures draft.text, draft.fields.description (todo), and draft.progress/risk/plans (summary)
    carry the exact same verified content including any verified model advice.
    """
    todo = draft_kind == "todo"
    progress_clean = assistant.sanitize_text((progress_text or "").strip())
    risk_clean = assistant.sanitize_text((risk_text or "").strip())
    plans_clean = assistant.sanitize_text((plans_text or "").strip())
    advice_clean = assistant.sanitize_text((advice_text or "").strip())

    if todo:
        # Respect the form's limit before composing the display, reserving space for verified advice.
        body = "\n".join(part for part in (progress_clean, risk_clean, plans_clean) if part)
        advice_clean = advice_clean[:800]
        available = 800 - len(advice_clean) - bool(advice_clean)
        if len(body) > available:
            body = body[:available - 1].rstrip() + "…" if available > 0 else ""
        description = "\n".join(part for part in (body, advice_clean) if part)
        full_text = "\n".join([assistant.sanitize_text(project.name), description]) if project else description
        suggested_title = (
            f"跟进：{assistant._clip(note.title, 40)}" if note
            else f"推进：{assistant._clip(top_pending['title'], 40)}" if top_pending
            else f"{project.name} 后续事项跟进" if project else "待办跟进建议"
        )
        payload = {
            "kind": "todo",
            "title": assistant.sanitize_text(title),
            "text": full_text,
            "fields": {
                "title": assistant._clip(suggested_title, 60),
                "description": description,
                "priority": "high" if (top_pending and (top_pending.get("overdue") or top_pending.get("block_reason"))) else "medium",
                "block_reason": assistant._clip(top_pending["block_reason"], 120)
                if (top_pending and top_pending.get("block_reason")) else "",
            },
        }
        if project:
            payload["project_id"] = project.pk
            payload["project_name"] = project.name
        return payload

    # Summary draft: append advice into plans so both draft.text and draft.plans include it identically.
    combined_plans = "\n".join(part for part in (plans_clean, advice_clean) if part)
    header = f"{project.name}　{headline}".strip() if (project and headline) else (project.name if project else title)
    text_lines = [assistant.sanitize_text(header)]
    if progress_clean:
        text_lines.append(progress_clean)
    if risk_clean:
        text_lines.append("目前的风险是" + risk_clean if not risk_clean.startswith("目前的风险") else risk_clean)
    if combined_plans:
        text_lines.append(combined_plans)

    payload = {
        "kind": "summary",
        "title": assistant.sanitize_text(title),
        "text": "\n".join(text_lines),
    }
    if progress_clean:
        payload["progress"] = progress_clean
    if risk_clean:
        payload["risk"] = risk_clean
    if combined_plans:
        payload["plans"] = combined_plans
    if project and not project.archived_at and can_write_summary(user, project):
        payload["project_id"] = project.pk
    return payload


def _current_context_project(context):
    pid = context.get("project_id")
    if pid is None:
        m = assistant._PROJECT_ROUTE_RE.match(context.get("route") or "")
        if m:
            pid = int(m.group(1))
    if not pid:
        return None
    return Project.objects.filter(pk=pid, deleted_at__isnull=True).select_related("group", "reporter").first()


def _current_context_meeting(context):
    mid = context.get("meeting_id")
    if mid is None:
        m = assistant._MEETING_ROUTE_RE.match(context.get("route") or "")
        if m:
            mid = int(m.group(1))
    if not mid:
        return None
    return Meeting.objects.filter(pk=mid, voided_at__isnull=True).select_related("host").first()


def _exec_personal_work_summary(user, args, *, state):
    """Read authorized personal work summary material via writing_sources.material (no private drafts, no writes)."""
    today = timezone.localdate()
    prev_ps = state.get("personal_summary") if isinstance(state.get("personal_summary"), dict) else {}

    period = args.get("period") or ""
    date_range = args.get("date_range") or ""
    start = _parse_iso_date(args.get("start_date")) if args.get("start_date") else None
    end = _parse_iso_date(args.get("end_date")) if args.get("end_date") else None
    status_filter = args.get("status_filter") or "all"

    if start or end:
        start = start or end
        end = end or start
        if not period:
            period = "day" if start == end else "custom"
    elif date_range:
        span = _period_to_bounds(date_range, today)
        if not span:
            return {"status": "error", "summary": "无法识别个人工作总结的日期范围。", "facts": "", "citations": [], "count": 0}
        start, end = span
        if not period:
            period = {"today": "day", "yesterday": "day", "week": "week", "last_week": "week",
                      "month": "month", "last_month": "month"}.get(date_range, "custom")
    elif period == "custom":
        return {"status": "error", "summary": "自定义周期需要明确日期。", "facts": "请指定起止日期。", "count": 0}
    elif period:
        default_range = {"day": "today", "week": "week", "month": "month"}.get(period, "today")
        start, end = _period_to_bounds(default_range, today)
    elif prev_ps.get("start_date") and prev_ps.get("end_date"):
        start = _parse_iso_date(prev_ps["start_date"]) or today
        end = _parse_iso_date(prev_ps["end_date"]) or start
        period = prev_ps.get("period") or ("day" if start == end else "custom")
        status_filter = args.get("status_filter") or prev_ps.get("status_filter", "all")
    else:
        period = "day"
        start, end = today, today

    if start > today:
        return {
            "status": "error",
            "summary": "尚未开始的日期无法生成工作总结，请选择今天或之前的日期。",
            "facts": "尚未开始的日期无法生成工作总结。",
            "citations": [],
            "count": 0,
            "scope": "本人",
            "label": "个人工作总结素材",
        }

    opt = writing_sources.options({
        "scene": "summary",
        "scope": "personal",
        "period": period,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    })
    doc, rows = writing_sources.material(user, opt, return_rows=True)
    # The same snapshot feeds the complete report and its task-only subsets.
    if status_filter == "done":
        filtered_rows = [r for r in rows if r["kind"] in ("task", "fix")]
    elif status_filter == "pending":
        filtered_rows = [r for r in rows if r["kind"] == "open"]
    else:
        filtered_rows = rows

    span_label = start.isoformat() if start == end else f"{start.isoformat()} 至 {end.isoformat()}"
    filter_label = {"all": "全部事项", "done": "仅已完成", "pending": "仅未完成"}[status_filter]
    period_label = writing_sources.PERIODS.get(period, "工作总结")
    user_label = assistant._display_name(user)

    citations = []
    seen = set()
    cite = partial(assistant._add_citation, citations, seen, user)
    if status_filter == "all":
        for c in doc.get("citations") or []:
            route = c["route"]
            ctype = "note" if "tab=board" in route else "event" if "tab=events" in route else "todo"
            cite(ctype=ctype, title=c["title"], subtitle=c["subtitle"], route=route)
    else:
        for r in filtered_rows:
            route = f"/projects/{r['projects'][0]['id']}"
            if r.get("milestone_id"):
                route = assistant._todo_route(r["projects"][0]["id"], r["milestone_id"], int(r["id"].split("-")[1]))
            elif r.get("event_key"):
                route += "?tab=events"
            pname = "、".join(p["name"] for p in r.get("projects", []))
            cite(ctype="event" if r.get("event_key") else "todo", title=r["title"],
                 subtitle=" · ".join(filter(None, [pname, r.get("status", ""), r.get("day", "")])), route=route)
    cite(ctype="summary", title="工作总结", subtitle="前往保存或继续编辑个人总结", route="/work-summaries")

    lines = [
        f"个人{period_label}素材 · {user_label} · {span_label}（范围：本人，筛选：{filter_label}）",
        "说明：仅统计当前登录用户本人经办的有效工作记录，未读取私密草稿，未自动保存。",
    ]

    if status_filter == "all":
        metrics = doc.get("metrics") or []
        if metrics:
            lines.append("统计指标：" + "，".join(f"{m['label']} {m['value']} 项" for m in metrics if m.get("value") is not None))
        for sec in doc.get("sections") or []:
            sec_title = sec["label"]
            sec_body = sec["text"].strip()
            if sec_body:
                lines.append(f"【{sec_title}】\n{sec_body}")
        if not rows:
            lines.append("该周期内本人暂无经办的工作记录。")
    else:
        lines.append(f"符合「{filter_label}」条件的本人记录共 {len(filtered_rows)} 项。")
        if filtered_rows:
            for r in filtered_rows:
                pname = "、".join(p["name"] for p in r.get("projects", []))
                line = f"[{pname}] " + delivery_line(r, personal=True)
                if r["kind"] == "open" and r.get("block"):
                    line += " · 阻塞原因 " + r["block"]
                lines.append(line)
        else:
            lines.append(f"该周期内本人暂无「{filter_label}」记录。")

    facts = assistant.sanitize_text("\n".join(lines))
    next_state = {
        "tool": "personal_summary",
        "personal_summary": {
            "period": period,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "status_filter": status_filter,
        },
    }
    status = "ok" if filtered_rows else "empty"
    # The document's full-period metrics may contain excluded work. Derive the
    # model's counts and the user-visible evidence from the same filtered rows.
    stats = assistant_workload.task_stats(
        ("todo" if r["source"] == "普通待办" else "remediation", r["kind"] != "open", r["block"], r["late"])
        for r in filtered_rows if r["kind"] in ("task", "fix", "open")
    )
    if status_filter == "all":
        for kind in ("note", "future"):
            stats["by_kind"][kind] = sum(r["kind"] == kind for r in filtered_rows)
    stats.update(next_state["personal_summary"], matched_total=len(filtered_rows), as_of=min(today, end).isoformat())
    return {
        "status": status,
        "summary": facts,
        "facts": facts,
        "citations": citations,
        "suggestions": ["精简一下", "只看未完成" if status_filter == "done" else "只留已完成", "我有哪些逾期待办？"],
        "scope": f"本人 · {span_label}",
        "label": f"个人{period_label}素材",
        "count": len(filtered_rows),
        "stats": stats,
        "state_patch": next_state,
    }


def _unresolved(message, *, status="not_found"):
    return {"status": status, "summary": message, "facts": message, "count": 0}


def _brief_text(value):
    # Source navigation stays in citations, including links pasted into free text.
    return re.sub(
        r"(?:https?://|/(?:projects|meetings|workbench|todos|api)(?=[/?#]))[^\s，。；、）】)]+",
        "[站内已隐藏链接]", assistant.sanitize_text(value), flags=re.I,
    )


def _brief_evidence(doc, groups):
    """Use only the old preview's outbound evidence, never its complete dashboard or source rows."""
    if not doc["citations"] or not doc["outline"]:
        return ""
    if doc["scene"] == "project":
        # A shared remediation can create additional project review groups.
        pid = doc["project_id"]
        if pid not in groups:
            return ""
        groups = {pid: groups[pid]}
    if doc["scene"] == "agenda":
        # The meeting title is in scope and the topic counts are rendered locally.
        doc = {**doc, "brief": ""}
    # Project slots can clip individual rows. Redact before truncation as well.
    for review in groups.values():
        review.name = _brief_text(review.name)
        for topic, entries in review.evidence.items():
            review.evidence[topic] = [
                (priority, _brief_text(phase), _brief_text(text)) for priority, phase, text in entries
            ]
    slots, limited = writing_templates.build_slots(doc, groups, "", "")
    # Prefer the detailed slots. The overview repeats their highlights and is
    # useful only when the detailed rows cannot all fit in a single tool result.
    details, overview = [], []
    for slot in slots.values():
        target = overview if slot.section == "overview" else details
        target.append(writing_templates.slot_evidence(doc["scene"], slot))
    if not details or limited or sum(map(len, details)) > 8000:
        details = overview + details
    facts = _brief_text("\n\n".join(details)).strip()
    if not facts:
        return ""
    if limited or len(facts) > 8000:
        notice = "\n\n仅列部分材料，完整记录请查看来源。"
        facts = facts[:8000 - len(notice)].rstrip() + notice
    return facts


def _exec_page_brief(user, args, *, context, state):
    from .writing import source_fingerprint

    scene = args["scene"]
    label = PAGE_BRIEFS[scene]
    source = context
    if args.get("use_previous"):
        source = state.get("page_brief")
        if not isinstance(source, dict) or source.get("scene") != scene:
            return _unresolved(f"没有可继续的{label}，请在对应页面重新生成。")

    ref = {"scene": scene}
    key = {"project": "project_id", "agenda": "meeting_id"}.get(scene)
    if key:
        pk = source.get(key)
        if type(pk) is not int or not 1 <= pk < 2**63:
            page = "项目详情" if scene == "project" else "会议预览"
            return _unresolved(f"无法确定{label}的对象，请在{page}页重新生成。")
        ref[key] = pk
    params = {**ref, "style": "brief"}
    if scene in ("project", "analytics"):
        params["layout"] = "projects"
    if scene == "project":
        params["scope"] = "project"
    groups = {}
    try:
        doc = writing_sources.material(user, writing_sources.options(params), groups)
    except Problem as exc:
        if exc.status == 404:
            return _unresolved(f"{exc}，请在对应页面重新选择。")
        raise
    # build_slots may append warnings. Revalidation must compare the original snapshot.
    fingerprint = source_fingerprint(doc)
    facts = _brief_evidence(doc, groups)
    local_metrics = _brief_text(doc["brief"]).strip()
    citations = []
    cite = partial(assistant._add_citation, citations, set(), user)
    for row in doc["citations"]:
        route = row["route"]
        if route.startswith("/meetings/"):
            kind = "meeting"
        elif "tab=events" in route:
            kind = "event"
        elif "tab=milestones" in route:
            kind = "todo"
        else:
            kind = "project"
        cite(ctype=kind, title=row["title"], subtitle=row["subtitle"], route=route)
        if len(citations) >= 12:
            break

    patch = {"tool": "page_brief", "page_brief": ref}
    if key:
        scope = assistant._clip(_brief_text(doc["citations"][0]["title"]), 80)
    else:
        scope = "本人工作台" if scene == "workbench" else "项目管理分析"
    if scene == "project":
        patch.update(project=ref["project_id"], project_name=scope)
    elif scene == "agenda":
        patch.update(meetings=[ref["meeting_id"]], meeting_focus={"id": ref["meeting_id"], "title": scope})
    empty = f"{label}暂无可核实的明细。"
    return {
        "status": "ok" if facts else "empty",
        "label": label,
        "scope": scope,
        "count": int(bool(facts)),
        "facts": facts or empty,
        "summary": "\n\n".join(filter(None, [local_metrics, facts or empty])),
        "local_metrics": local_metrics,
        "citations": citations,
        "state_patch": patch,
        "_source_hash": fingerprint,
    }


def _exec_query_tasks(user, args, *, context, state):
    today = timezone.localdate()
    scope = args.get("scope") or ""
    tool = state.get("tool")
    selector = any(args.get(key) for key in ("assignee_name", "project_name", "use_current_project"))
    if tool == "unresolved" and scope not in ("mine", "all") and not selector:
        return _unresolved("上次指定的对象未能确定，请明确项目、成员或查询范围。", status="ambiguous")
    previous = state.get("task_query") or {}
    # Filter-only refinements start from the last verified query, never from the newly open page.
    same_target = (not scope or scope in ("person", "project") and scope == previous.get("scope"))
    refine = bool(previous) and tool in ("mine", "tasks", "task") and same_target and not selector
    bundle = state.get("bundle") or []
    # An ordinal detail from a single list preserves its query. Keep both calls for replay.
    compound = len(bundle) > 1 and not (
        refine and tool == "task" and [step["tool"] for step in bundle] == ["query_tasks", "get_task_detail"]
    )
    if not scope and not selector:
        # Only the active source determines scope. A summary period is not a task schedule.
        brief = state.get("page_brief") if tool == "page_brief" else None
        scene = (brief or {}).get("scene")
        if tool == "personal_summary" or scene == "workbench":
            previous = {"scope": "mine"}
            refine = True
        elif tool in ("project", "summary", "todo_draft") or scene == "project":
            pid = brief.get("project_id") if scene == "project" else state.get("project")
            previous = {"scope": "project", "project_id": pid}
            refine = True
        elif tool == "task" and not previous:
            # Older detail references may predate the saved list filters.
            previous = {"scope": "mine" if state.get("mine") else "project", "project_id": state.get("project")}
            refine = True
    if refine:
        if compound:
            return _unresolved("上轮包含多个对象，请确认需要查询的成员或项目。", status="ambiguous")
        if previous["scope"] == "project" and not previous.get("project_id"):
            return _unresolved("未能确定有效项目，请重新指定项目。")
        args = dict(args)
        scope = previous["scope"]
        if not ({"status", "statuses"} & args.keys()):
            args["statuses"] = ["done"] if previous.get("done") else previous.get("flags", [])
            args.setdefault("either", previous.get("either", False))
        if not ({"date_by", "date_from", "date_to", "period"} & args.keys()):
            dates = previous.get("dates")
            if dates:
                args["date_by"], args["date_from"], args["date_to"] = dates
        args.setdefault("kind", previous.get("kind"))
        args.setdefault("archived", previous.get("archived"))
    assignee = None
    assignee_name = args.get("assignee_name") or ""
    if scope == "person" and not assignee_name:
        login = previous.get("assignee") or state.get("assignee")
        if compound or not login:
            return _unresolved("请明确要查询的经办人姓名或账号。", status="ambiguous")
        # A signed reference is a lookup hint, never a free-text partial match.
        people = Person.objects.filter(username=login, is_active=True)
        if previous.get("assignee_id"):
            people = people.filter(pk=previous["assignee_id"])
        assignee = people.only("id", "username", "first_name").first()
        if not assignee:
            return _unresolved("上次查询的经办人已不可用，请重新指定成员。")
    elif assignee_name:
        res_status, person, candidates = entities.resolve_person_strict(assignee_name)
        if res_status == "not_found":
            msg = f"未找到名为「{assignee_name}」的在职成员，请核对姓名或账号（未执行全站查询）。"
            return {
                "status": "not_found",
                "summary": msg,
                "facts": msg,
                "citations": [],
                "suggestions": ["我有哪些待办？", "成员待办负荷"],
                "scope": assignee_name,
                "label": "查询待办",
                "count": 0,
            }
        if res_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多位匹配「{assignee_name}」的成员（{names}），请指明具体姓名或账号。"
            return {
                "status": "ambiguous",
                "summary": msg,
                "facts": msg,
                "citations": [{"type": "todo", "title": "待办列表", "route": "/todos", "subtitle": "按经办人筛选"}],
                "suggestions": [f"{c['name']}有哪些逾期待办？" for c in candidates[:3]],
                "scope": assignee_name,
                "label": "确认成员",
                "count": 0,
            }
        if res_status == "self":
            scope = "mine"
        elif scope == "mine" and person != user:
            return _unresolved("本人范围与指定经办人不一致，请确认查询对象。", status="ambiguous")
        elif not person:
            return _unresolved("请明确经办人姓名或账号。")
        else:
            assignee = person
            scope = "person"

    project = None
    focused = False
    project_name = args.get("project_name") or ""
    if refine and previous.get("project_id"):
        project = Project.objects.filter(pk=previous["project_id"]).first()
        if not project:
            return _unresolved("上次查询的项目已不可用，请重新指定项目。")
        focused = True
    elif project_name:
        p_status, proj, candidates = entities.resolve_project_strict(project_name)
        if p_status == "not_found":
            msg = f"未找到名为「{project_name}」的项目，请核对项目名称（未执行全站查询）。"
            return {
                "status": "not_found",
                "summary": msg,
                "facts": msg,
                "citations": [{"type": "project", "title": "项目管理", "subtitle": "查看有效项目", "route": "/projects"}],
                "suggestions": ["全部项目进展"],
                "scope": project_name,
                "label": "查询待办",
                "count": 0,
            }
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配「{project_name}」的项目（{names}），请指明具体项目全名。"
            return {
                "status": "ambiguous",
                "summary": msg,
                "facts": msg,
                "citations": [{"type": "project", "title": c["name"], "subtitle": "打开项目详情", "route": f"/projects/{c['id']}"}
                              for c in candidates[:4]],
                "suggestions": [f"{c['name']}有哪些逾期待办？" for c in candidates[:3]],
                "scope": project_name,
                "label": "确认项目",
                "count": 0,
            }
        project = proj
        if not project:
            return _unresolved("请明确项目名称。")
        focused = True
    elif args.get("use_current_project"):
        project = _current_context_project(context)
        if not project:
            msg = "未找到当前页面对应的有效项目，请打开项目详情或提供项目全名。"
            return {
                "status": "not_found",
                "summary": msg,
                "facts": msg,
                "citations": [{"type": "project", "title": "项目管理", "subtitle": "选择项目", "route": "/projects"}],
                "suggestions": ["全部项目进展"],
                "scope": "当前项目",
                "label": "查询待办",
                "count": 0,
            }
        focused = True
    elif args.get("scope") == "project":
        # Do not substitute a different open page for a stale or ambiguous signed object.
        prior_id = state.get("project") or previous.get("project_id")
        current = _current_context_project(context)
        if compound or (current and prior_id and current.pk != prior_id):
            return _unresolved("有多个可能的项目，请明确要查询的项目名称。", status="ambiguous")
        if prior_id:
            project = Project.objects.filter(pk=prior_id, deleted_at__isnull=True).first()
        else:
            project = current
        if not project:
            return _unresolved("未能确定有效项目，请指定项目名称或打开相应项目。")
        focused = True

    # Build flags / done strictly from args (zero parsing of full multi-project user sentence!).
    statuses = list(args.get("statuses") or [])
    if args.get("status") and args["status"] != "all" and args["status"] not in statuses:
        statuses.append(args["status"])
    done = "done" in statuses and len(statuses) == 1
    flags = [s for s in statuses if s in ("overdue", "blocked", "due_soon", "pending")]
    either = bool(args.get("either", False))
    if either and "done" in statuses and flags:
        flags.append("done")

    kind_arg = args.get("kind") or "all"
    kind = "todo" if kind_arg == "todo" else "all"
    remediation = kind_arg == "remediation"

    # Build date window strictly from args.
    date_by = args.get("date_by") or ""
    date_from = _parse_iso_date(args.get("date_from")) if args.get("date_from") else None
    date_to = _parse_iso_date(args.get("date_to")) if args.get("date_to") else None
    period = args.get("period") or ""
    if date_by == "unscheduled":
        window = ("unscheduled", None, None)
    elif date_from or date_to:
        start = date_from or date_to
        end = date_to or date_from
        window = (date_by or ("completed" if done else "period"), start, end)
    elif period and period != "all":
        span = _period_to_bounds(period, today)
        if not span:
            return {"status": "error", "summary": "时间范围取值无效。", "facts": "", "citations": [], "count": 0}
        window = (date_by or ("completed" if done else "period"), *span)
    else:
        window = ("", None, None)

    archived_arg = args.get("archived") or ""
    if archived_arg == "active":
        archived = False
    elif archived_arg == "archived":
        archived = True
    elif archived_arg == "all":
        archived = None
    elif project:
        archived = bool(project.archived_at or project.status in ("completed", "paused"))
    else:
        archived = None

    topic = "mine" if (scope == "mine" and assignee is None) else "tasks"
    result = assistant_workload.query_work_items(
        user,
        topic=topic,
        question="",
        context={},
        project=project,
        assignee=assignee,
        flags=flags,
        either=either,
        done=done,
        kind=kind,
        remediation=remediation,
        window=window,
        archived=archived,
        focused=focused,
        include_stats=True,
    )
    focus = result.get("_focus") or {}
    task_refs = focus.get("tasks") or []
    task_query = {
        "scope": "mine" if topic == "mine" else ("person" if assignee else ("project" if project else "all")),
        "assignee": assignee.username if assignee else "",
        "assignee_id": assignee.pk if assignee else None,
        "assignee_name": assistant._display_name(assignee) if assignee else "",
        "project_id": project.pk if project else None,
        "project_name": project.name if project else "",
        "flags": flags,
        "either": either,
        "done": done,
        "kind": kind_arg,
        "remediation": remediation,
        "dates": [str(v) if v else "" for v in window],
        "archived": archived_arg or "",
    }
    next_state = {
        **focus,
        "tool": topic,
        "project": project.pk if project else None,
        "assignee": assignee.username if assignee else "",
        "task_query": task_query,
        "tasks": task_refs,
    }
    scope_label = (
        f"{project.name} · {assistant._display_name(assignee)}" if (project and assignee)
        else assistant._display_name(assignee) if assignee
        else (f"本人 · {project.name}" if project else "本人") if topic == "mine"
        else project.name if project else "全站"
    )
    total = result["_total_matched"]
    date_basis, first_day, last_day = task_query["dates"]
    return {
        "status": "ok" if total else "empty",
        "summary": result["answer"],
        "facts": result["answer"],
        "citations": result["citations"],
        "suggestions": result["suggestions"],
        "scope": scope_label,
        "label": "个人任务" if topic == "mine" else "任务与整改",
        "count": total,
        "displayed_count": result["_displayed_count"],
        "stats": {
            **result["_stats"], "displayed_count": result["_displayed_count"], "as_of": today.isoformat(),
            "date_by": date_basis or "all", "start_date": first_day, "end_date": last_day,
            "status_filter": statuses or ["all"], "either": either, "kind_filter": kind_arg,
        },
        "state_patch": next_state,
    }


def _exec_get_task_detail(user, args, *, state):
    from . import assistant_agent

    idx = args.get("ref_index")
    res = assistant_agent.task_detail(user, f"第{idx}项", state)
    patch = res.get("state") or {}
    has_hit = patch.get("tool") == "task" and bool(patch.get("tasks"))
    if has_hit:
        patch["tasks"] = state["tasks"]
        patch["task_ref_index"] = idx
        # A detail reached from another source must not revive an unrelated list's filters.
        patch["task_query"] = state.get("task_query") if state.get("tool") in ("mine", "tasks", "task") else None
    return {
        "status": "ok" if has_hit else "not_found",
        "summary": res["answer"],
        "facts": res["answer"],
        "citations": res.get("citations", []),
        "suggestions": res.get("suggestions", []),
        "scope": res.get("scope", "待办详情"),
        "label": res.get("label", "待办详情"),
        "count": 1 if has_hit else 0,
        "state_patch": patch,
    }


def _exec_query_projects(user, args):
    today = timezone.localdate()
    topic = "involved" if args.get("scope") == "involved" else "projects"
    status = args.get("status") or "all"
    flags = [status] if status in ("overdue", "blocked", "pending") else []
    period = args.get("period") or ""
    if period and period != "all":
        span = _period_to_bounds(period, today)
        window = ("period", *span) if span else ("", None, None)
    else:
        window = ("", None, None)
    archived_arg = args.get("archived") or ""
    archived = False if archived_arg == "active" else (True if archived_arg == "archived" else None)
    with_summary = bool(args.get("with_summary", True))

    result = assistant_workload.query_work_items(
        user,
        topic=topic,
        question="",
        context={},
        flags=flags,
        either=False,
        done=False,
        window=window,
        archived=archived,
        with_summary=with_summary,
        include_stats=True,
    )
    focus = result.get("_focus") or {}
    proj_ids = focus.get("projects") or []
    return {
        "status": "ok" if proj_ids else "empty",
        "summary": result["answer"],
        "facts": result["answer"],
        "citations": result["citations"],
        "suggestions": result["suggestions"],
        "scope": "我参与的项目" if topic == "involved" else "全站项目",
        "label": "项目总览",
        "count": result["_total_matched"],
        "displayed_count": result["_displayed_count"],
        "stats": {
            "matched_total": result["_total_matched"], "displayed_count": result["_displayed_count"],
            "as_of": today.isoformat(), "date_by": window[0] or "all",
            "start_date": str(window[1] or ""), "end_date": str(window[2] or ""),
            "status_filter": status, "tasks": result["_stats"],
        },
        "state_patch": {**focus, "tool": "projects", "projects": proj_ids},
    }


def _exec_get_project_brief(user, args, *, context, state, question):
    project = None
    if args.get("project_name"):
        p_status, proj, candidates = entities.resolve_project_strict(args["project_name"])
        if p_status == "not_found":
            msg = f"未找到名为「{args['project_name']}」的项目，请核对项目全名。"
            return {
                "status": "not_found", "summary": msg, "facts": msg,
                "citations": [{"type": "project", "title": "项目管理", "subtitle": "查看有效项目", "route": "/projects"}],
                "suggestions": ["全部项目进展"], "scope": args["project_name"], "label": "项目进展", "count": 0,
            }
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配「{args['project_name']}」的项目（{names}），你想查哪一个？"
            return {
                "status": "ambiguous", "summary": msg, "facts": msg,
                "citations": [{"type": "project", "title": c["name"], "subtitle": "打开项目详情", "route": f"/projects/{c['id']}"}
                              for c in candidates[:4]],
                "suggestions": [f"{c['name']}进度怎么样？" for c in candidates[:3]],
                "scope": args["project_name"], "label": "确认项目", "count": 0,
            }
        project = proj
    elif args.get("ref_index") is not None:
        pids = state.get("projects") or []
        idx = args["ref_index"]
        if 1 <= idx <= len(pids):
            project = Project.objects.filter(pk=pids[idx - 1], deleted_at__isnull=True).select_related("group", "reporter").first()
        if not project:
            msg = f"找不到第 {idx} 个项目，请重新查询项目列表。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["全部项目进展"], "scope": "项目", "label": "项目进展", "count": 0}
    elif args.get("use_current_project"):
        project = _current_context_project(context)
    elif state.get("project"):
        project = Project.objects.filter(pk=state["project"], deleted_at__isnull=True).select_related("group", "reporter").first()

    if not project:
        msg = "还不能确定是哪一个项目。请告诉我项目全名，或打开项目详情后再问。"
        return {
            "status": "not_found", "summary": msg, "facts": msg,
            "citations": [{"type": "project", "title": "项目列表", "route": "/projects", "subtitle": "选择项目"}],
            "suggestions": ["全部项目进展"], "scope": "项目", "label": "确认项目", "count": 0,
        }

    text, cites, suggestions = assistant._build_project_overview_answer(user, project, question)
    text = assistant.sanitize_text(text)
    next_state = {"tool": "project", "project": project.pk, "project_name": project.name}
    if state.get("projects"):
        next_state["projects"] = list(state["projects"])
    return {
        "status": "ok",
        "summary": text,
        "facts": text,
        "citations": cites,
        "suggestions": suggestions,
        "scope": project.name,
        "label": "项目进展",
        "count": 1,
        "state_patch": next_state,
    }


def _exec_search_notes(user, args, *, context, state):
    today = timezone.localdate()
    project = None
    paging = set(args) == {"page"}
    if paging:
        if "page" not in state:
            return _unresolved("没有可继续翻页的经验列表，请先检索经验。")
        pid = state.get("note_project_id", state.get("project"))
        if pid:
            project = Project.objects.filter(pk=pid, deleted_at__isnull=True).first()
            if not project:
                return _unresolved("原经验列表的项目已不可用，请重新选择项目。")
        args = {**state.get("filters", {}), "keyword": state.get("term", ""),
                "updated": state.get("updated", False), "page": args["page"]}
    elif args.get("project_name"):
        p_status, proj, candidates = entities.resolve_project_strict(args["project_name"])
        if p_status == "not_found":
            msg = f"未找到项目「{args['project_name']}」，无法检索该项目的经验。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近有哪些新增的经验帖？"], "scope": args["project_name"], "label": "检索经验", "count": 0}
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配项目（{names}），请明确项目名称。"
            return {"status": "ambiguous", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "确认项目", "count": 0}
        project = proj
    elif args.get("use_current_project"):
        project = _current_context_project(context)
        if not project:
            msg = "未找到当前页面对应的有效项目。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近有哪些新增的经验帖？"], "scope": "当前项目", "label": "检索经验", "count": 0}

    updated = bool(args.get("updated", False))
    field = "updated_at" if updated else "created_at"
    period = args.get("period") or ""
    window = _period_to_bounds(period, today) if (period and period != "all") else None
    if paging:
        dates = state.get("note_dates", state.get("dates")) or []
        if dates:
            if len(dates) != 2 or not all(_parse_iso_date(day) for day in dates):
                return _unresolved("原经验列表的日期范围已失效，请重新检索。")
            window = tuple(date.fromisoformat(day) for day in dates)
    term = (args.get("keyword") or "").strip()
    page = max(0, int(args.get("page") or 1) - 1)

    rows = note_rows(user)
    scope = [project.name if project else "全站"]
    if project:
        rows = rows.filter(project=project)
    if window:
        left, right = window
        start_dt, end_dt = local_date_bounds(left, right)
        rows = rows.filter(**{field + "__gte": start_dt, field + "__lt": end_dt})
        scope.append(str(left) if left == right else f"{left} 至 {right}")
    filters = {}
    if args.get("mine"):
        rows = rows.filter(author=user)
        filters["mine"] = True
        scope.append("我发布的")
    if args.get("favorite"):
        rows = rows.filter(is_favorite=True)
        filters["favorite"] = True
        scope.append("我的收藏")
    if args.get("pinned"):
        rows = rows.filter(pinned=True)
        filters["pinned"] = True
        scope.append("置顶")
    if args.get("category"):
        cat = args["category"]
        rows = rows.filter(category=cat)
        filters["category"] = cat
        scope.append(assistant.NOTE_CATEGORY_LABELS.get(cat, cat))
    if term:
        rows = knowledge.ranked_notes(rows, knowledge.concepts(term), term)
        scope.append(f"“{term}”")
    if window or not term:
        rows = rows.order_by("-" + field, "-pk")

    total = rows.count()
    page = min(page, max(0, (total - 1) // knowledge.PAGE_SIZE))
    offset = page * knowledge.PAGE_SIZE
    notes = list(rows.prefetch_related(None)[offset:offset + knowledge.PAGE_SIZE])

    verb = "更新" if updated else ("新增" if window else "查到")
    scope_text = " · ".join(scope)
    info = f"{scope_text}，{verb} {total} 篇经验。" if total else f"{scope_text}，没有符合条件的{verb if window else ''}经验。"
    if total > len(notes):
        info += f"以下是第 {offset + 1} 至 {offset + len(notes)} 篇。"

    lines, citations = [info], []
    cite = partial(assistant._add_citation, citations, set(), user)
    for idx, note in enumerate(notes, 1):
        instant = timezone.localtime(getattr(note, field))
        author = assistant._display_name(note.author)
        lines.append(f"{idx}. 《{assistant._clip(note.title, 65)}》　{note.project.name} · {author} · {instant:%m-%d %H:%M}")
        cite(ctype="note", title=note.title, subtitle=f"{note.project.name} · {author} · {instant:%m-%d %H:%M}", route=knowledge.note_link(note))
    cite(ctype="note", title="经验知识库", subtitle="查看经验和筛选条件",
         route="/knowledge" + (f"?project_id={project.pk}" if project else ""))

    suggestions = []
    if notes:
        suggestions.extend(["第一篇讲了什么？", "简单总结一下" if len(notes) == 1 else "对比一下这几篇"])
    if total > offset + len(notes):
        suggestions.append("下一页")
    if page > 0:
        suggestions.append("上一页")

    note_ids = [n.pk for n in notes]
    note_entries = [
        {"id": n.pk, "title": assistant._clip(n.title, 80), "project_id": n.project_id, "project_name": n.project.name}
        for n in notes
    ]
    next_state = {
        "tool": "notes",
        "ids": note_ids,
        "list_ids": note_ids,
        "note_list": note_entries,
        "selected_notes": [],
        "page": page,
        "term": term,
        "updated": updated,
        "dates": [str(day) for day in window] if window else [],
        "note_dates": [str(day) for day in window] if window else [],
        "note_project_id": project.pk if project else None,
        "filters": filters,
        "project": project.pk if project else None,
    }
    list_meta = {
        "kind": "notes", "page": page + 1, "total": total,
        "has_prev": page > 0, "has_next": total > offset + len(notes),
    }
    text = assistant.sanitize_text("\n".join(lines))
    return {
        "status": "ok" if notes else "empty",
        "summary": text,
        "facts": text,
        "citations": citations,
        "suggestions": suggestions,
        "scope": scope[0],
        "label": (verb if window else "查找") + "经验",
        "count": total,
        "displayed_count": len(notes),
        "state_patch": next_state,
        "list_meta": list_meta,
    }


def _exec_read_notes(user, args, *, state):
    list_ids = list(state.get("list_ids", state.get("ids")) or [])
    selected_ids = list(state.get("selected_notes") or [])
    ref_indices = args.get("ref_indices") or []
    short_title = (args.get("short_title") or "").strip()
    all_listed = bool(args.get("all_listed", False))
    focus = args.get("focus", "overview")

    target_ids = []
    if ref_indices:
        if not list_ids:
            msg = "当前没有已检索的经验列表，请先搜索经验文章。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近有哪些新增的经验帖？"], "scope": "经验", "label": "读取经验", "count": 0}
        invalid = [i for i in ref_indices if not (1 <= i <= len(list_ids))]
        if invalid:
            msg = f"经验列表共有 {len(list_ids)} 篇，序号 {invalid} 超出范围。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": [f"第{i}篇讲了什么？" for i in range(1, min(3, len(list_ids)) + 1)], "scope": "经验", "label": "读取经验", "count": 0}
        target_ids = [list_ids[i - 1] for i in ref_indices]
    elif short_title:
        if list_ids:
            target_ids = knowledge.title_matches(user, list_ids, short_title)
        if len(target_ids) > 1:
            return _unresolved("当前列表有多篇匹配该标题，请指定文章序号。", status="ambiguous")
        if not target_ids:
            msg = f"当前列表中没有可见的「{short_title}」经验。请先重新检索，再按序号选择。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近有哪些新增的经验帖？"], "scope": short_title, "label": "读取经验", "count": 0}
    elif all_listed:
        target_ids = list_ids[:5]
    elif selected_ids:
        target_ids = selected_ids[:5]
    elif list_ids:
        target_ids = list_ids[:5]

    if not target_ids or not set(target_ids).issubset(list_ids):
        msg = "还没有选定要阅读的经验文章，请先搜索经验，再按序号选择。"
        return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近有哪些新增的经验帖？"], "scope": "经验", "label": "读取经验", "count": 0}

    read_res = knowledge.reading(user, state, target_ids, emphasis=focus)
    if "_evidence" not in read_res:
        return {
            "status": "not_found",
            "summary": read_res["answer"],
            "facts": read_res["answer"],
            "citations": read_res.get("citations", []),
            "suggestions": read_res.get("suggestions", []),
            "scope": read_res.get("scope", "经验"),
            "label": "读取经验",
            "count": 0,
        }
    return {
        "status": "ok",
        "summary": read_res["answer"],
        "facts": read_res["_evidence"],
        "citations": read_res["citations"],
        "suggestions": read_res.get("suggestions", []),
        "scope": read_res.get("scope", f"所选 {len(target_ids)} 篇经验"),
        "label": "读取经验原文与关联事件",
        "count": len(target_ids),
        "stats": read_res["stats"],
        "state_patch": read_res["state"],
    }


def _exec_query_meetings(user, args):
    today = timezone.localdate()
    rows = Meeting.objects.filter(voided_at__isnull=True).select_related("host")
    scope = "全部日期"
    start = _parse_iso_date(args.get("start_date")) if args.get("start_date") else None
    end = _parse_iso_date(args.get("end_date")) if args.get("end_date") else None
    period = args.get("period") or ""
    if start or end:
        start = start or end
        end = end or start
        left, right = local_date_bounds(start, end)
        rows = rows.filter(Q(scheduled_at__gte=left, scheduled_at__lt=right)
                           | Q(scheduled_at=None, start_date__lte=end, end_date__gte=start))
        scope = str(start) if start == end else f"{start} 至 {end}"
    elif period and period != "all":
        span = _period_to_bounds(period, today)
        if span:
            start, end = span
            left, right = local_date_bounds(start, end)
            rows = rows.filter(Q(scheduled_at__gte=left, scheduled_at__lt=right)
                               | Q(scheduled_at=None, start_date__lte=end, end_date__gte=start))
            scope = str(start) if start == end else f"{start} 至 {end}"
    status = args.get("status") or "all"
    if status != "all":
        rows = rows.filter(status=status)
    kind = args.get("kind") or "all"
    if kind != "all":
        rows = rows.filter(kind=kind)

    total = rows.count()
    visible = list(rows.order_by("-start_date", "-pk")[:5])
    lines = [f"{scope}，共 {total} 场。" + ("以下展示前 5 场。" if total > len(visible) else "")]
    citations = []
    cite = partial(assistant._add_citation, citations, set(), user)
    for i, mtg in enumerate(visible, 1):
        if mtg.scheduled_at:
            when = timezone.localtime(mtg.scheduled_at).strftime("%Y-%m-%d %H:%M")
        else:
            when = ("" if mtg.status == "ended" else "时间待定，") + f"汇报周期 {mtg.start_date} 至 {mtg.end_date}"
        st_lbl = assistant.MEETING_STATUS_LABELS.get(mtg.status, mtg.status)
        lines.append(f"{i}. {mtg.title}（{st_lbl}）　{when}")
        route = f"/meetings/{mtg.pk}" + ("/minutes" if mtg.status == "ended" else "")
        cite(ctype="meeting", title=mtg.title, subtitle=st_lbl + " · " + when, route=route)
    cite(ctype="meeting", title="会议中心", subtitle="查看全部会议", route="/meetings")

    text = assistant.sanitize_text("\n".join(lines))
    m_ids = [m.pk for m in visible]
    return {
        "status": "ok" if visible else "empty",
        "summary": text,
        "facts": text,
        "citations": citations,
        "suggestions": ["第一场的议程和结论是什么？"] if visible else ["最近的会议有哪些？"],
        "scope": scope,
        "label": "会议列表",
        "count": total,
        "displayed_count": len(visible),
        "state_patch": {"tool": "meetings", "meetings": m_ids, "meeting_focus": {},
                        "meeting_list": [{"id": m.pk, "title": m.title} for m in visible]},
        "list_meta": {"kind": "meetings", "page": 1, "total": total, "has_prev": False, "has_next": False},
    }


def _exec_get_meeting_detail(user, args, *, context, state):
    meeting = None
    prev_focus = state.get("meeting_focus") if isinstance(state.get("meeting_focus"), dict) else {}

    if args.get("meeting_title"):
        m_status, mtg, candidates = entities.resolve_meeting_strict(args["meeting_title"])
        if m_status == "not_found":
            msg = f"未找到名为「{args['meeting_title']}」的有效会议。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [{"type": "meeting", "title": "会议中心", "route": "/meetings", "subtitle": "查看会议"}], "suggestions": ["最近的会议有哪些？"], "scope": args["meeting_title"], "label": "会议详情", "count": 0}
        if m_status == "ambiguous":
            names = "、".join(c["title"] for c in candidates)
            msg = f"找到多场匹配「{args['meeting_title']}」的会议（{names}），请先按日期查询后再选第几场。"
            return {"status": "ambiguous", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近的会议有哪些？"], "scope": args["meeting_title"], "label": "确认会议", "count": 0}
        meeting = mtg
    elif args.get("ref_index") is not None:
        mids = [m["id"] for m in state["meeting_list"]] if "meeting_list" in state else state.get("meetings") or []
        idx = args["ref_index"]
        if 1 <= idx <= len(mids):
            meeting = Meeting.objects.filter(pk=mids[idx - 1], voided_at__isnull=True).select_related("host").first()
        if not meeting:
            msg = f"找不到第 {idx} 场会议，请重新查询会议列表。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": ["最近的会议有哪些？"], "scope": "会议", "label": "会议详情", "count": 0}
    elif args.get("use_current_meeting"):
        meeting = _current_context_meeting(context)
    elif prev_focus.get("id"):
        meeting = Meeting.objects.filter(pk=prev_focus["id"], voided_at__isnull=True).select_related("host").first()
    elif state.get("meetings") and len(state["meetings"]) == 1:
        meeting = Meeting.objects.filter(pk=state["meetings"][0], voided_at__isnull=True).select_related("host").first()
    else:
        meeting = _current_context_meeting(context)

    if not meeting:
        msg = "还不能确定是哪一场会议。请告诉我会议标题，或打开会议详情后再问。"
        return {"status": "not_found", "summary": msg, "facts": msg, "citations": [{"type": "meeting", "title": "会议中心", "route": "/meetings", "subtitle": "选择会议"}], "suggestions": ["最近的会议有哪些？"], "scope": "会议", "label": "确认会议", "count": 0}

    # Use the edition and revision as one pair. KM and execution have independent counters.
    ctx_mtg = _current_context_meeting(context)
    page = context if ctx_mtg and ctx_mtg.pk == meeting.pk else {}
    prior = prev_focus if prev_focus.get("id") == meeting.pk else {}
    sources = (page, prior) if args.get("use_current_meeting") else (prior, page)
    edition = args.get("edition") or next((s.get("edition", "execution") for s in sources
                                            if s.get("edition") or s.get("revision")), "execution")
    revision = args.get("revision") or next((s["revision"] for s in sources
                                              if s.get("revision") and s.get("edition", "execution") == edition), None)
    if meeting.status != "ended" and revision:
        return _unresolved("会议尚未结束，没有可核对的指定版次纪要。")

    eff_context = {}
    extra_sections = []
    if meeting.status == "ended":
        revisions = MinutesRevision.objects.filter(meeting=meeting, edition=edition)
        if revision:
            revisions = revisions.filter(revision=revision)
        saved = revisions.order_by("-revision", "-pk").first()
        if saved:
            revision = saved.revision
            raw_sections = saved.sections or []
        elif revision in (None, 1) and isinstance(meeting.snapshot, dict):
            revision = 1
            detail = meeting_detail(meeting, include_execution=False)
            raw_sections = meetings_mod.minutes_sections(detail, edition, by_stage=True)
        elif revision:
            label = "KM 版" if edition == "km" else "执行版"
            return _unresolved(f"会议「{meeting.title}」的{label}纪要不存在第 {revision} 版。")
        else:
            raw_sections = []
        eff_context["edition"] = edition
        if revision:
            eff_context["revision"] = revision
        if raw_sections:
            ed_label = "KM 版" if edition == "km" else "执行版"
            extra_sections.append(f"【{ed_label}纪要 · 第 {revision} 版】")
            for sec in raw_sections[:12]:
                if not isinstance(sec, dict):
                    continue
                heading = sec.get("heading") or ""
                sec_lines = [line.strip() for line in (sec.get("lines") or []) if isinstance(line, str) and line.strip()]
                if heading or sec_lines:
                    extra_sections.append((heading + "：" if heading else "") + "；".join(sec_lines[:10]))
                if len(sec_lines) > 10:
                    extra_sections.append("本节仅列前 10 条，请打开纪要查看其余记录。")
            if len(raw_sections) > 12:
                extra_sections.append("仅列前 12 节，请打开纪要查看其余记录。")

    text, cites, suggestions = assistant._build_meeting_answer(user, meeting, "", eff_context)
    facts = assistant.sanitize_text(text + ("\n\n" + "\n".join(extra_sections) if extra_sections else ""))
    meeting_focus = {"id": meeting.pk, "title": meeting.title, **eff_context}

    next_state = {
        "tool": "meeting",
        "meetings": [meeting.pk],
        "meeting_focus": meeting_focus,
    }
    if state.get("meeting_list"):
        next_state["meeting_list"] = list(state["meeting_list"])
    return {
        "status": "ok",
        "summary": assistant.sanitize_text(text),
        "facts": facts,
        "citations": cites,
        "suggestions": suggestions,
        "scope": meeting.title + (f" · {'KM 版' if edition == 'km' else '执行版'} V{revision}" if revision else ""),
        "label": "会议议程与纪要",
        "count": 1,
        "state_patch": next_state,
    }


def _exec_query_events_milestones(user, args, *, context):
    today = timezone.localdate()
    kind = args.get("kind") or "events"
    project = None
    if args.get("project_name"):
        p_status, proj, candidates = entities.resolve_project_strict(args["project_name"])
        if p_status == "not_found":
            msg = f"未找到项目「{args['project_name']}」，无法查询其{'生产事件' if kind == 'events' else '里程碑'}。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "生产事件" if kind == "events" else "里程碑", "count": 0}
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配项目（{names}），请指明具体项目全名。"
            return {"status": "ambiguous", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "确认项目", "count": 0}
        project = proj
    elif args.get("use_current_project"):
        project = _current_context_project(context)
        if not project:
            msg = "未找到当前页面对应的有效项目。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": "当前项目", "label": "生产事件" if kind == "events" else "里程碑", "count": 0}

    start = _parse_iso_date(args.get("start_date")) if args.get("start_date") else None
    end = _parse_iso_date(args.get("end_date")) if args.get("end_date") else None
    period = args.get("period") or ""
    if start or end:
        window = ("period", start or end, end or start)
    elif period and period != "all":
        span = _period_to_bounds(period, today)
        window = ("period", *span) if span else ("", None, None)
    else:
        window = ("", None, None)

    res = assistant_workload.query_work_items(
        user, topic=kind, question="", context={}, project=project, window=window, focused=bool(project),
    )
    return {
        "status": "ok" if res["_total_matched"] else "empty",
        "summary": res["answer"],
        "facts": res["answer"],
        "citations": res["citations"],
        "suggestions": res.get("suggestions", []),
        "scope": project.name if project else "全站",
        "label": "生产事件" if kind == "events" else "里程碑",
        "count": res["_total_matched"],
        "displayed_count": res["_displayed_count"],
        "state_patch": {"tool": kind, "project": project.pk if project else None},
    }


def _exec_ops_report(user, args, *, context):
    report_type = args.get("report_type") or "risks"
    topic = "health" if report_type == "risks" else report_type
    project = None
    if args.get("project_name"):
        p_status, proj, candidates = entities.resolve_project_strict(args["project_name"])
        if p_status == "not_found":
            msg = f"未找到项目「{args['project_name']}」。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "运行报表", "count": 0}
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配项目（{names}），请指明具体项目全名。"
            return {"status": "ambiguous", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "确认项目", "count": 0}
        project = proj
    elif args.get("use_current_project"):
        project = _current_context_project(context)
        if not project:
            return _unresolved("当前页面没有可查询的项目，请提供项目名称。")
    if topic == "handover" and not project:
        return _unresolved("交接材料需要指定一个项目。")
    q_hint = "我的" if args.get("mine") else ""
    report_info = {}
    text, cites = assistant_reports.answer(topic, user, q_hint, project, focus=report_info)
    count = report_info.get("count", 1)
    clean = assistant.sanitize_text(text)
    labels = {
        "health": "需要关注的项目", "weekly": "本周工作汇报", "load": "成员待办负荷",
        "stale": "长期未更新的项目", "repeated": "重复故障", "handover": "项目交接材料", "previous": "上周会议未完工作",
        "remediation": "逾期整改任务",
    }
    return {
        "status": "ok" if count else "empty",
        "summary": clean,
        "facts": clean,
        "citations": cites,
        "suggestions": ["哪些任务已经逾期？"],
        "scope": (project.name if project else ("在办项目" if topic in ("health", "stale", "load", "remediation") else "全站"))
                 + (" · 本人" if args.get("mine") else ""),
        "label": labels.get(topic, "运行报表"),
        "count": count,
        "state_patch": {"tool": report_type, "report": topic, "project": project.pk if project else None, "query": q_hint},
    }


def _exec_search_site(user, args, *, context):
    keyword = (args.get("keyword") or "").strip()
    proj = _current_context_project(context)
    mtg = _current_context_meeting(context)
    text, cites, sugg = assistant._build_fulltext_search_answer(user, keyword, project=proj, meeting=mtg)
    clean = assistant.sanitize_text(text)
    has_hit = any(c["type"] != "manual" or c["title"] != assistant.MANUAL_TITLE for c in cites)
    return {
        "status": "ok" if has_hit else "empty",
        "summary": clean,
        "facts": clean,
        "citations": cites,
        "suggestions": sugg,
        "scope": "全站",
        "label": "站内综合搜索",
        "count": len(cites) if has_hit else 0,
        "state_patch": {"tool": "search"},
    }


def _exec_open_guide(user, args, *, context, question):
    feature = args.get("feature") or ""
    if feature == "使用手册":
        matches = assistant._match_manual_sections(question)
        if not matches:
            return _unresolved("使用手册中未匹配到相关章节，请补充要操作的功能。")
        text, cites, suggestions = assistant._build_manual_answer(user, question, matches)
        clean = assistant.sanitize_text(text)
        return {
            "status": "ok", "summary": clean, "facts": clean, "citations": cites,
            "scope": feature, "label": feature, "suggestions": suggestions,
            "count": sum(c["route"] == "#manual" and c["type"] == "manual" for c in cites),
            "state_patch": {"tool": "guide"},
        }
    info = assistant._navigation_answer(user, feature, context, question)
    info.pop("_navigation", None)
    clean = assistant.sanitize_text(info["answer"])
    return {
        "status": "ok",
        "summary": clean,
        "facts": clean,
        "citations": info.get("citations", []),
        "suggestions": info.get("suggestions", []),
        "scope": feature,
        "label": "功能入口",
        "count": len(info.get("citations", [])),
        "state_patch": {"tool": "guide"},
        "navigation": feature,
    }


def _exec_prepare_draft(user, args, *, context, state):
    from . import assistant_agent

    draft_kind = args.get("draft_kind") or "summary"
    tool = "todo_draft" if draft_kind == "todo" else "summary"

    note = None
    project = None
    if args.get("project_name"):
        p_status, proj, candidates = entities.resolve_project_strict(args["project_name"])
        if p_status == "not_found":
            msg = f"未找到项目「{args['project_name']}」，无法整理草稿。"
            return {"status": "not_found", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "整理草稿", "count": 0}
        if p_status == "ambiguous":
            names = "、".join(c["name"] for c in candidates)
            msg = f"找到多个匹配项目（{names}），请先确认项目全名。"
            return {"status": "ambiguous", "summary": msg, "facts": msg, "citations": [], "suggestions": [], "scope": args["project_name"], "label": "确认项目", "count": 0}
        project = proj
    elif args.get("use_current_project"):
        project = _current_context_project(context)
    elif args.get("note_ref_index") is not None:
        note, problem = knowledge.resolve_note(user, state, args["note_ref_index"])
        if problem:
            return {"status": "not_found", "summary": problem["answer"], "facts": problem["answer"], "citations": problem.get("citations", []), "suggestions": problem.get("suggestions", []), "scope": "经验", "label": "整理草稿", "count": 0}
        project = note.project
    else:
        if state.get("tool") in ("notes", "note", "related") and (state.get("selected_notes") or state.get("ids")):
            note, problem = knowledge.resolve_note(user, state, None)
            if problem:
                return _unresolved(problem["answer"], status="ambiguous" if problem.get("state") else "not_found")
            project = note.project
        if not project and state.get("project"):
            project = Project.objects.filter(pk=state["project"], deleted_at__isnull=True).select_related("group", "reporter").first()
            if not project:
                return _unresolved("之前指定的项目已不可用，请重新选择项目。")
        if not project:
            project = _current_context_project(context)

    if not project and not note:
        msg = "还不能确定要基于哪一个项目或经验整理草稿。请告诉我项目全名，或先查一次目标项目/经验。"
        return {"status": "not_found", "summary": msg, "facts": msg, "citations": [{"type": "project", "title": "项目管理", "route": "/projects", "subtitle": "选择项目"}], "suggestions": ["全部项目进展"], "scope": "草稿", "label": "确认对象", "count": 0}

    res = assistant_agent.draft(user, project, note, tool)
    draft_obj = res.get("draft")
    meta = res.get("_draft_meta") or {}
    # The full draft and its sources stay local. Only the pending actions need a suggested follow-up.
    pending = meta.get("plans_text", "") if meta.get("top_pending") else ""
    facts = ("待核对事项：" + assistant.sanitize_text(pending)
             + "\n只提供一条核对建议，用动词开头，六十字以内，不重复清单，不编造进展。"
             if pending else "没有待核对的任务，无须补充建议。")
    return {
        "status": "ok" if draft_obj else "not_found",
        "summary": res["answer"],
        "facts": facts if draft_obj else assistant.sanitize_text(res["answer"]),
        "citations": res.get("citations", []),
        "suggestions": res.get("suggestions", []),
        "scope": res.get("scope", project.name if project else "草稿"),
        "label": "待办建议" if draft_kind == "todo" else "周会发言草稿",
        "count": 1 if draft_obj else 0,
        "draft": draft_obj,
        "_draft_meta": res.get("_draft_meta"),
        "state_patch": res.get("state") or {},
    }


def execute_tool(user, raw_name, raw_args, *, context=None, state=None, question=""):
    """Validate arguments and execute a single read-only tool with live user ACL checks."""
    context = context or {}
    state = state or {}
    name, args, err = validate_tool_call(raw_name, raw_args)
    if err:
        return {
            "tool": name or str(raw_name),
            "args": {},
            "status": "error",
            "error": err,
            "summary": f"工具参数校验未通过：{err}",
            "facts": f"工具参数校验未通过：{err}",
            "citations": [],
            "suggestions": [],
            "scope": "",
            "label": TOOL_SPECS.get(name, {}).get("label", "参数校验"),
            "count": 0,
        }

    try:
        if name == "get_personal_work_summary_material":
            out = _exec_personal_work_summary(user, args, state=state)
        elif name == "get_page_brief":
            out = _exec_page_brief(user, args, context=context, state=state)
        elif name == "query_tasks":
            out = _exec_query_tasks(user, args, context=context, state=state)
        elif name == "get_task_detail":
            out = _exec_get_task_detail(user, args, state=state)
        elif name == "query_projects":
            out = _exec_query_projects(user, args)
        elif name == "get_project_brief":
            out = _exec_get_project_brief(user, args, context=context, state=state, question=question)
        elif name == "search_notes":
            out = _exec_search_notes(user, args, context=context, state=state)
        elif name == "read_notes":
            out = _exec_read_notes(user, args, state=state)
        elif name == "query_meetings":
            out = _exec_query_meetings(user, args)
        elif name == "get_meeting_detail":
            out = _exec_get_meeting_detail(user, args, context=context, state=state)
        elif name == "query_events_milestones":
            out = _exec_query_events_milestones(user, args, context=context)
        elif name == "get_ops_report":
            out = _exec_ops_report(user, args, context=context)
        elif name == "search_site":
            out = _exec_search_site(user, args, context=context)
        elif name == "open_guide":
            out = _exec_open_guide(user, args, context=context, question=question)
        elif name == "prepare_draft":
            out = _exec_prepare_draft(user, args, context=context, state=state)
        else:
            out = {"status": "error", "error": "未知工具", "summary": "未知工具", "facts": "", "citations": [], "count": 0}
    except Problem as exc:
        out = {
            "status": "error",
            "error": str(exc),
            "summary": f"无权限或参数不可用：{exc}",
            "facts": f"无权限或参数不可用：{exc}",
            "citations": [],
            "suggestions": [],
            "scope": "",
            "label": TOOL_SPECS[name]["label"],
            "count": 0,
        }

    out["tool"] = name
    out["args"] = args
    out.setdefault("label", TOOL_SPECS[name]["label"])
    for field in ("scope", "label", "error", "facts", "summary"):
        if field in out:
            out[field] = assistant.sanitize_text(out[field])
    out.setdefault("scope", "")
    out.setdefault("citations", [])
    out.setdefault("suggestions", [])
    out.setdefault("count", 0)
    out.setdefault("state_patch", {})
    return out
