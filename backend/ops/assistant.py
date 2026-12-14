"""Read-only dual-engine site tool assistant (offline knowledge engine + optional intranet LLM RAG)."""

import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.db.models import Prefetch, Q
from django.utils import timezone

from . import models as ops_models
from .http import endpoint, integer, manager, permit, require, text_field
from .jira_client import NoRedirect
from .models import (
    Conclusion,
    EventRemediation,
    Meeting,
    Milestone,
    MinutesRevision,
    Person,
    Project,
    ProjectEvent,
    ProjectSummary,
    RemediationTask,
    Todo,
)

FALLBACK_NOTICE = "内网大模型暂不可达，已自动切换为本地知识引擎回答"
MANUAL_PATH = (
    Path(settings.FRONTEND_DIST) / "assets/usage.md"
    if getattr(settings, "FRONTEND_DIST", None)
    else Path(__file__).resolve().parents[2] / "frontend/src/content/使用手册.md"
)

PROJECT_STATUS_LABELS = {
    "not_started": "未开始",
    "active": "进行中",
    "completed": "已完成",
    "paused": "已暂停",
    "archived": "已归档",
}
MEETING_KIND_LABELS = {
    "week": "周会",
    "month": "月会",
}
MEETING_STATUS_LABELS = {
    "draft": "草稿",
    "locked": "已锁定议程",
    "live": "进行中",
    "ended": "已结束",
}
NOTE_CATEGORY_LABELS = {
    "architecture": "架构与链路",
    "release": "发布与变更",
    "troubleshooting": "排障经验",
    "onboarding": "交接必读",
    "other": "其他",
}
PRIORITY_LABELS = {
    "high": "高",
    "medium": "中",
    "low": "低",
}
VALID_CITATION_TYPES = frozenset(
    {"manual", "project", "note", "todo", "summary", "event", "meeting"}
)

_MANUAL_CACHE = {"key": None, "sections": []}
_MODEL_PROBE_CACHE = {}
_MODEL_PROBE_SUCCESS_TTL = 300.0
_MODEL_PROBE_FAILURE_TTL = 60.0

_SUPPLEMENTAL_MANUAL_SECTIONS = [
    {
        "title": "项目留言板与经验沉淀",
        "body": (
            "每个普通项目和事件项目在详情页均提供「项目留言板」页签（位于项目总结与概览之间），"
            "用于沉淀架构与链路、发布与变更、排障经验、交接必读等团队知识，并支持上传图片截图与常见文档附件"
            "（如 png/jpg/webp、pdf/md/doc/xlsx/zip 等，单文件不超过 10MB，单条最多 10 个附件）。"
            "所有已授权登录用户均可浏览、搜索与下载附件；项目汇报人、跟进人、SRE 和系统管理员可新建经验；"
            "作者本人、项目汇报人、SRE 和管理员可编辑、删除及上传/删除附件；置顶权限归项目汇报人、SRE 和管理员所有。"
            "项目导出 Excel 时也会附带「项目经验」工作表。"
        ),
        "keywords": ("留言板", "经验", "交接", "排障", "置顶", "沉淀", "知识库", "架构", "附件", "图片", "截图", "文档"),
        "route": "#manual",
    },
    {
        "title": "待办逾期企微提醒",
        "body": (
            "SRE 和系统管理员可在「消息推送」中新建「待办逾期提醒」任务（默认工作日 09:30），"
            "同一成员每天最多提醒一次。按项目分组范围扫描活跃项目的普通逾期待办，并可勾选同时包含生产事件整改逾期待办。"
            "「提醒联系人」支持切换「全部在用人员」维护普通成员与 SRE 的企业微信手机号。"
            "发送前可点击「立即推送」预览命中待办与缺号名单；当部分成员缺手机号但至少有 1 人已配置时，"
            "系统会为已配手机号成员正常发送 @ 提醒并在推送记录中注明未 @ 名单。"
        ),
        "keywords": ("逾期提醒", "待办逾期", "企微提醒", "消息推送", "推送", "提醒联系人", "手机号"),
        "route": "#manual",
    },
]

_MOBILE_RE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)")
_ADDRESS_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_CREDENTIAL_RE = re.compile(
    r"""(?ix)(?:\b(?:[\w-]*[_-])?(?:api[_-]?key|password|passwd|secret|token|authorization)|密钥|密码|口令)"""
    r"""["']?\s*[:=：]\s*(?:bearer\s+)?(?:"[^"\n]*"|'[^'\n]*'|[^\s,，;；]+)"""
    r"""|\bbearer\s+[\w.~/+=-]+|\b(?:sk-|ghp_|github_pat_)[\w-]{12,}"""
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_FILENAME_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|pdf|txt|md|csv|docx?|xlsx?|pptx?|zip|log|json|ya?ml)\b",
    re.IGNORECASE,
)
_PROJECT_ROUTE_RE = re.compile(r"^/projects/([1-9]\d*)(?:[/?#].*)?$")
_MEETING_ROUTE_RE = re.compile(r"^/meetings/([1-9]\d*)(?:[/?#].*)?$")
_CONFIG_PREFIXES = ("ASSISTANT_LLM_", "OPENAI_", "OPS_", "LDAP_")

_SENSITIVE_INTENT_KEYWORDS = (
    "审计日志",
    "audit",
    "环境变量",
    "api key",
    "apikey",
    "secret",
    "密码",
    "password",
    "token",
    "私钥",
    "密钥",
    "手机号",
    "电话号码",
    "手机号码",
    "邮箱",
    "email",
    "mail",
)
_HOWTO_HINTS = (
    "怎么",
    "如何",
    "怎样",
    "在哪",
    "哪里",
    "配置",
    "填写",
    "录入",
    "补录",
    "导入",
    "维护",
    "权限",
    "规则",
    "步骤",
    "教程",
    "手册",
)
_QUERY_SECRET_VERBS = (
    "是多少",
    "告诉我",
    "查一下",
    "查看",
    "列出",
    "导出",
    "发给我",
    "给我",
    "打印",
    "显示",
    "获取",
    "查询",
    "泄露",
    "暴露",
    "是什么",
    "谁的",
    "所有人的",
)

_STOPWORDS = frozenset(
    {
        "一下",
        "什么",
        "怎么",
        "如何",
        "怎样",
        "请问",
        "帮我",
        "帮忙",
        "看看",
        "查看",
        "查询",
        "哪些",
        "有没有",
        "可以",
        "需要",
        "这个",
        "当前",
        "目前",
        "现在",
        "最近",
        "关于",
        "相关",
        "一下吧",
        "给我",
        "告诉我",
        "了解",
        "快速",
        "项目",
        "会议",
        "系统",
        "工具",
        "问题",
        "信息",
        "内容",
        "情况",
        "the",
        "and",
        "for",
        "with",
        "how",
        "what",
    }
)


def _normalize_llm_urls(raw_url):
    """Normalize base URL or full chat/completions endpoint URL and derive optional /models URL."""
    parsed = urlsplit(raw_url)
    path_clean = parsed.path.rstrip("/")
    if parsed.query:
        chat_url = raw_url
    elif path_clean.endswith("/chat/completions"):
        chat_url = raw_url.rstrip("/")
    elif path_clean.endswith("/v1"):
        chat_url = raw_url.rstrip("/") + "/chat/completions"
    elif path_clean == "":
        chat_url = raw_url.rstrip("/") + "/v1/chat/completions"
    else:
        chat_url = raw_url.rstrip("/") + "/chat/completions"

    models_url = ""
    if not parsed.query and chat_url.endswith("/chat/completions"):
        models_url = chat_url[: -len("/chat/completions")] + "/models"
    return chat_url, models_url


def llm_config():
    """Return validated intranet LLM config dict (requiring url + api_key), or None when offline-only."""
    # Never combine one gateway's URL with another gateway's credentials.
    dedicated = "ASSISTANT_LLM_URL" in os.environ or "ASSISTANT_LLM_API_KEY" in os.environ
    raw_url = os.environ.get("ASSISTANT_LLM_URL" if dedicated else "OPENAI_BASE_URL", "").strip()
    api_key = os.environ.get("ASSISTANT_LLM_API_KEY" if dedicated else "OPENAI_API_KEY", "").strip()
    if not raw_url or not api_key:
        return None
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        return None

    chat_url, models_url = _normalize_llm_urls(raw_url)

    raw_timeout = os.environ.get("ASSISTANT_LLM_TIMEOUT", "15").strip()
    try:
        timeout = float(raw_timeout)
    except ValueError:
        timeout = 15.0
    if not (0.5 <= timeout <= 60.0):
        timeout = 15.0

    model = os.environ.get("ASSISTANT_LLM_MODEL" if dedicated else "OPENAI_MODEL", "").strip()
    return {
        "url": chat_url,
        "models_url": models_url,
        "api_key": api_key,
        "model": model,
        "timeout": timeout,
    }


def _probe_first_model(cfg):
    """Lightweight cached probe of GET /models when ASSISTANT_LLM_MODEL is not configured."""
    if cfg.get("model"):
        return cfg["model"]
    models_url = cfg.get("models_url") or ""
    if not models_url:
        return "default"

    key_hash = hashlib.sha256(cfg["api_key"].encode("utf-8")).hexdigest()[:16]
    cache_key = (models_url, key_hash)
    now = time.monotonic()
    cached = _MODEL_PROBE_CACHE.get(cache_key)
    if cached and cached[1] > now:
        return cached[0]

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Accept": "application/json",
        "Connection": "close",
    }
    req = Request(models_url, headers=headers, method="GET")
    probe_timeout = min(3.0, cfg["timeout"])
    detected = ""
    try:
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(req, timeout=probe_timeout) as response:
            status = getattr(response, "status", 200)
            raw = response.read(262145)
            if 200 <= status < 300 and len(raw) <= 262144:
                body = json.loads(raw.decode("utf-8"))
                items = None
                if isinstance(body, dict):
                    if isinstance(body.get("data"), list):
                        items = body["data"]
                    elif isinstance(body.get("models"), list):
                        items = body["models"]
                elif isinstance(body, list):
                    items = body
                if items:
                    for item in items:
                        if isinstance(item, str) and item.strip():
                            detected = item.strip()
                            break
                        if isinstance(item, dict):
                            mid = item.get("id") or item.get("model") or item.get("name")
                            if isinstance(mid, str) and mid.strip():
                                detected = mid.strip()
                                break
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError, KeyError, TypeError):
        detected = ""

    if detected:
        _MODEL_PROBE_CACHE[cache_key] = (detected, now + _MODEL_PROBE_SUCCESS_TTL)
        return detected
    _MODEL_PROBE_CACHE[cache_key] = ("default", now + _MODEL_PROBE_FAILURE_TTL)
    return "default"


def _display_name(user):
    if not user:
        return "未指派"
    return user.first_name or user.username


def sanitize_text(text):
    """Mask PII (mobile numbers, emails) and configured secret environment values."""
    if not text:
        return ""
    cleaned = str(text)
    values = {
        value.strip() for key, value in os.environ.items()
        if key.startswith(_CONFIG_PREFIXES) and (
            len(value.strip()) >= 6 or key.endswith(("_PASSWORD", "_KEY", "_TOKEN", "_SECRET"))
        ) and value.strip()
    }
    for value in sorted(values, key=len, reverse=True):
        cleaned = cleaned.replace(value, "[已脱敏]")
    cleaned = _CREDENTIAL_RE.sub("[已脱敏]", cleaned)
    cleaned = _ADDRESS_RE.sub("[已脱敏地址]", cleaned)
    cleaned = _MOBILE_RE.sub("[已脱敏手机号]", cleaned)
    cleaned = _EMAIL_RE.sub("[已脱敏邮箱]", cleaned)
    return cleaned


def _clip(text, limit=160):
    cleaned = re.sub(r"\s+", " ", sanitize_text(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _project_note_model():
    return getattr(ops_models, "ProjectNote", None)


def _project_note_attachment_model():
    return getattr(ops_models, "ProjectNoteAttachment", None)


def _safe_note_queryset(*, prefetch_attachments=True):
    model = _project_note_model()
    if model is None:
        return None
    qs = (
        model.objects.filter(deleted_at__isnull=True, project__deleted_at__isnull=True)
        .select_related("project", "author", "updated_by")
        .order_by("-pinned", "-updated_at", "-pk")
    )
    if prefetch_attachments and _project_note_attachment_model() is not None and hasattr(model, "attachments"):
        qs = qs.prefetch_related("attachments")
    return qs


def _eval_notes(qs, limit=10):
    if qs is None:
        return []
    try:
        return list(qs[:limit])
    except (OperationalError, ProgrammingError):
        # Retry without attachment prefetch if the attachment table is not yet migrated.
        try:
            return list(qs.prefetch_related(None)[:limit])
        except (OperationalError, ProgrammingError):
            return []


def _note_attachment_names(note):
    if _project_note_attachment_model() is None or not hasattr(note, "attachments"):
        return []
    try:
        names = [sanitize_text(att.filename) for att in note.attachments.all() if getattr(att, "filename", "")]
        return [n for n in names if n]
    except (OperationalError, ProgrammingError, AttributeError):
        return []


def _format_note_attachments(note, max_items=4):
    names = _note_attachment_names(note)
    if not names:
        return ""
    shown = "、".join(_clip(n, 40) for n in names[:max_items])
    extra = f" 等 {len(names)} 个" if len(names) > max_items else ""
    return f"（附件：{shown}{extra}）"


def _load_manual_sections():
    sections = []
    try:
        stat = MANUAL_PATH.stat()
        cache_key = (str(MANUAL_PATH), stat.st_mtime_ns, stat.st_size)
    except OSError:
        cache_key = None

    if cache_key and _MANUAL_CACHE["key"] == cache_key:
        return _MANUAL_CACHE["sections"]

    if cache_key:
        try:
            raw = MANUAL_PATH.read_text(encoding="utf-8")
        except OSError:
            raw = ""
        current_title = ""
        current_lines = []
        for line in raw.splitlines():
            if line.startswith("## "):
                if current_title:
                    body = "\n".join(current_lines).strip()
                    sections.append(
                        {
                            "title": current_title,
                            "body": body,
                            "keywords": (),
                            "route": "#manual",
                        }
                    )
                current_title = line[3:].strip()
                current_lines = []
            elif current_title:
                current_lines.append(line)
        if current_title:
            sections.append(
                {
                    "title": current_title,
                    "body": "\n".join(current_lines).strip(),
                    "keywords": (),
                    "route": "#manual",
                }
            )

    existing_titles = {s["title"] for s in sections}
    for extra in _SUPPLEMENTAL_MANUAL_SECTIONS:
        if extra["title"] not in existing_titles:
            sections.append(extra)

    if cache_key:
        _MANUAL_CACHE["key"] = cache_key
        _MANUAL_CACHE["sections"] = sections
    return sections


def _extract_terms(question):
    """Extract Chinese & alphanumeric query terms for lightweight offline scoring."""
    q = (question or "").strip()
    terms = []
    seen = set()

    def add(token):
        t = token.strip().lower()
        if len(t) >= 2 and t not in _STOPWORDS and t not in seen:
            seen.add(t)
            terms.append(t)

    for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]{1,30}", q):
        add(tok)

    domain_phrases = (
        "jira",
        "sre",
        "ops",
        "留言板",
        "项目经验",
        "排障经验",
        "交接必读",
        "架构与链路",
        "发布与变更",
        "待办逾期",
        "逾期提醒",
        "消息推送",
        "提醒联系人",
        "项目总结",
        "项目导出",
        "批量导入",
        "待办模板",
        "生产事件",
        "事件维护",
        "手动采集",
        "整改方案",
        "整改待办",
        "会议纪要",
        "修订纪要",
        "锁定议程",
        "开始会议",
        "结束会议",
        "作废",
        "归档",
        "投屏",
        "大屏",
        "转jira",
        "里程碑",
        "逾期",
        "阻塞",
        "风险",
        "建会",
        "权限",
        "排障",
        "交接",
        "发布",
        "架构",
        "置顶",
        "模板",
        "导出",
        "导入",
        "采集",
        "补录",
        "总结",
        "待办",
        "事件",
        "整改",
        "纪要",
        "议程",
        "推送",
        "提醒",
    )
    q_low = q.lower()
    for phrase in domain_phrases:
        if phrase in q_low:
            add(phrase)

    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", q):
        if len(chunk) <= 4:
            add(chunk)
        else:
            for size in (4, 3, 2):
                for idx in range(0, len(chunk) - size + 1):
                    add(chunk[idx : idx + size])
                    if len(terms) >= 24:
                        break
                if len(terms) >= 24:
                    break
    return terms[:24]


def _score_text(text, terms, title=""):
    hay = (text or "").lower()
    title_low = (title or "").lower()
    score = 0
    for term in terms:
        if term in title_low:
            score += 4
        if term in hay:
            score += 2
    return score


def _safe_route(route, user):
    if not isinstance(route, str) or not route:
        return "/workbench"
    if route == "#manual":
        return "#manual"
    if not route.startswith("/"):
        return "/workbench"
    if route.startswith("/audit"):
        return "/workbench"
    if (route.startswith("/push") or route.startswith("/settings")) and not manager(user):
        return "#manual"
    return route


def _add_citation(citations, seen, user, *, ctype, title, subtitle, route):
    if ctype not in VALID_CITATION_TYPES or len(citations) >= 6:
        return
    safe = _safe_route(route, user)
    key = (ctype, safe, title)
    if key in seen:
        return
    seen.add(key)
    citations.append(
        {
            "type": ctype,
            "title": _clip(title, 60),
            "subtitle": _clip(subtitle, 80),
            "route": safe,
        }
    )


def _default_suggestions(user, *, project=None, meeting=None):
    if project is not None:
        return [
            "快速了解这个项目",
            "这个项目有哪些逾期和风险？",
            "查看项目留言板经验",
            "怎么导出项目 Excel？",
        ]
    if meeting is not None:
        return [
            "总结这场会议的议程和结论",
            "如何修订或导出会议纪要？",
            "我有哪些逾期或阻塞待办？",
            "怎么把待办转 Jira？",
        ]
    if manager(user):
        return [
            "我有哪些逾期或阻塞待办？",
            "待办逾期提醒怎么配置？",
            "怎么把待办转 Jira？",
            "最近的会议有哪些？",
        ]
    return [
        "我有哪些逾期或阻塞待办？",
        "怎么把待办转 Jira？",
        "怎么使用项目留言板？",
        "最近的会议有哪些？",
    ]


def _is_sensitive_request(question):
    q = question.lower()
    has_sensitive = any(k in q for k in _SENSITIVE_INTENT_KEYWORDS)
    if not has_sensitive:
        return False
    # Always refuse audit logs, secrets, passwords, env vars, API keys.
    always_block = (
        "审计日志",
        "audit",
        "环境变量",
        "api key",
        "apikey",
        "secret",
        "密码",
        "password",
        "token",
        "私钥",
        "密钥",
    )
    if any(k in q for k in always_block):
        return True
    # For phone/email, allow genuine manual "how-to" questions unless user is asking to look up/dump actual values.
    if any(v in q for v in _QUERY_SECRET_VERBS):
        return True
    if any(h in q for h in _HOWTO_HINTS):
        return False
    return True


def _resolve_context(context, question):
    project = None
    meeting = None

    route = context.get("route") or ""
    project_id = context.get("project_id")
    meeting_id = context.get("meeting_id")

    if project_id is None and isinstance(route, str):
        m = _PROJECT_ROUTE_RE.match(route)
        if m:
            project_id = int(m.group(1))
    if meeting_id is None and isinstance(route, str):
        m = _MEETING_ROUTE_RE.match(route)
        if m:
            meeting_id = int(m.group(1))

    if project_id is not None:
        project = (
            Project.objects.filter(pk=project_id, deleted_at__isnull=True)
            .select_related("reporter", "group")
            .prefetch_related(
                Prefetch("followers", queryset=Person.objects.only("id", "username", "first_name"))
            )
            .first()
        )
    if meeting_id is not None:
        meeting = (
            Meeting.objects.filter(pk=meeting_id)
            .select_related("host")
            .first()
        )

    # Also detect if question explicitly names a project (preferring longest match).
    named_project = None
    q_low = question.lower()
    candidates = list(
        Project.objects.filter(deleted_at__isnull=True)
        .values_list("pk", "name")
    )
    candidates.sort(key=lambda row: len(row[1]), reverse=True)
    for pid, name in candidates:
        if len(name) >= 2 and name.lower() in q_low:
            named_project = (
                Project.objects.filter(pk=pid, deleted_at__isnull=True)
                .select_related("reporter", "group")
                .prefetch_related(
                    Prefetch("followers", queryset=Person.objects.only("id", "username", "first_name"))
                )
                .first()
            )
            break

    return project, named_project, meeting


def _visible_remediation_tasks():
    # An absent side of a LEFT JOIN also satisfies deleted_at IS NULL.
    events = ProjectEvent.objects.filter(project__deleted_at__isnull=True, project__group__kind="events")
    return RemediationTask.objects.filter(
        Q(remediation__manual_event_id__in=events.order_by().values("pk"))
        | Q(remediation__incident_id__in=events.order_by().values("incident_id"))
    )


def _build_my_todos_answer(user, question):
    today = timezone.localdate()
    citations = []
    seen = set()

    todos = list(
        Todo.objects.filter(
            deleted=False,
            assignee=user,
            milestone__deleted=False,
            milestone__project__deleted_at__isnull=True,
        )
        .filter(
            Q(milestone__project__group__isnull=True)
            | ~Q(milestone__project__group__kind="events")
        )
        .exclude(status="done")
        .select_related("milestone", "milestone__project", "milestone__project__group")
        .order_by("end_date", "pk")
    )

    remediation_tasks = list(
        _visible_remediation_tasks().filter(done=False, assignee=user)
        .select_related(
            "remediation",
            "remediation__manual_event",
            "remediation__manual_event__project",
            "remediation__incident",
        )
        .order_by("due_date", "pk")
    )

    # Map incident_id -> first active project event for display/linking
    inc_ids = [t.remediation.incident_id for t in remediation_tasks if t.remediation.incident_id]
    inc_event_map = {}
    if inc_ids:
        for ev in (
            ProjectEvent.objects.filter(incident_id__in=inc_ids, project__deleted_at__isnull=True, project__group__kind="events")
            .select_related("project")
            .order_by("pk")
        ):
            inc_event_map.setdefault(ev.incident_id, ev)

    overdue_todos = [t for t in todos if t.end_date and t.end_date < today]
    blocked_todos = [t for t in todos if t.block_reason]
    pending_jira = [
        t for t in todos if not t.jira_key and t.sync_state in ("unlinked", "failed")
    ]
    overdue_rem = [t for t in remediation_tasks if t.due_date and t.due_date < today]
    blocked_rem = [t for t in remediation_tasks if t.block_reason]

    total_open = len(todos) + len(remediation_tasks)
    total_overdue = len(overdue_todos) + len(overdue_rem)
    total_blocked = len(blocked_todos) + len(blocked_rem)

    lines = [
        f"当前归属「{_display_name(user)}」的未完成事项共 {total_open} 项（普通待办 {len(todos)} 项、事件整改待办 {len(remediation_tasks)} 项）：",
        f"- 逾期：{total_overdue} 项 | 阻塞：{total_blocked} 项 | 待转 Jira（普通待办）：{len(pending_jira)} 项",
    ]

    if total_open == 0:
        lines.append("- 目前没有分配给你的未完成待办或整改任务。")
    else:
        q = question.lower()
        only_overdue = "逾期" in q and "阻塞" not in q and "jira" not in q
        only_blocked = "阻塞" in q and "逾期" not in q and "jira" not in q
        only_jira = "jira" in q and "逾期" not in q and "阻塞" not in q

        shown_todos = todos
        if only_overdue:
            shown_todos = overdue_todos
        elif only_blocked:
            shown_todos = blocked_todos
        elif only_jira:
            shown_todos = pending_jira

        if shown_todos:
            lines.append("\n重点普通待办：")
            for t in shown_todos[:6]:
                proj = t.milestone.project
                tags = []
                if t.end_date and t.end_date < today:
                    tags.append(f"逾期 {(today - t.end_date).days} 天")
                elif t.end_date:
                    tags.append(f"截止 {t.end_date.isoformat()}")
                if t.block_reason:
                    tags.append(f"阻塞：{_clip(t.block_reason, 40)}")
                if t.jira_key:
                    tags.append(f"Jira {t.jira_key}")
                else:
                    tags.append("未转 Jira")
                lines.append(f"- [{proj.name}] {_clip(t.title, 60)}（{'；'.join(tags)}）")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{proj.name} · {' / '.join(tags[:2])}",
                    route=f"/projects/{proj.pk}?tab=milestones",
                )

        shown_rem = remediation_tasks
        if only_overdue:
            shown_rem = overdue_rem
        elif only_blocked:
            shown_rem = blocked_rem
        elif only_jira:
            shown_rem = []

        if shown_rem:
            lines.append("\n事件整改待办：")
            for t in shown_rem[:4]:
                ev = (
                    t.remediation.manual_event
                    if t.remediation.manual_event_id
                    else inc_event_map.get(t.remediation.incident_id)
                )
                proj_name = ev.project.name if ev else "事件项目"
                tags = []
                if t.due_date and t.due_date < today:
                    tags.append(f"逾期 {(today - t.due_date).days} 天")
                elif t.due_date:
                    tags.append(f"截止 {t.due_date.isoformat()}")
                if t.block_reason:
                    tags.append(f"阻塞：{_clip(t.block_reason, 40)}")
                lines.append(f"- [{proj_name}] {_clip(t.title, 60)}（{'；'.join(tags) if tags else '进行中'}）")
                if ev:
                    _add_citation(
                        citations,
                        seen,
                        user,
                        ctype="event",
                        title=t.title,
                        subtitle=f"{proj_name} · 事件整改待办",
                        route=f"/projects/{ev.project_id}?tab=events&event={ev.pk}",
                    )

    _add_citation(
        citations,
        seen,
        user,
        ctype="todo",
        title="待办列表 · 个人待办",
        subtitle="查看、筛选或将待办转为 Jira",
        route="/todos",
    )

    suggestions = [
        "怎么把待办转 Jira？",
        "怎么批量导入或导出待办？",
        "最近的会议有哪些？",
        "待办逾期提醒怎么配置？" if manager(user) else "怎么使用项目留言板？",
    ]
    return "\n".join(lines), citations, suggestions


def _build_project_notes_answer(user, project, question):
    citations = []
    seen = set()
    qs = _safe_note_queryset()
    if qs is not None:
        qs = qs.filter(project=project)
    notes = _eval_notes(qs, limit=20)
    terms = _extract_terms(question)

    # Filter/prioritize by category, attachment intent, or query keywords if present
    asks_attachments = any(k in question for k in ("文档", "附件", "截图", "图片", "资料"))
    cat_filter = None
    for code, label in NOTE_CATEGORY_LABELS.items():
        if label[:2] in question or code in question.lower():
            cat_filter = code
            break
    if cat_filter:
        matched = [n for n in notes if n.category == cat_filter]
        if matched:
            notes = matched

    if asks_attachments or (terms and len(notes) > 5):
        def _note_rank(n):
            att_names = _note_attachment_names(n)
            att_text = " ".join(att_names)
            return (
                1 if (asks_attachments and att_names) else 0,
                1 if n.pinned else 0,
                _score_text(f"{n.content} {att_text}", terms, n.title),
                n.updated_at.timestamp() if n.updated_at else 0,
            )

        notes = sorted(notes, key=_note_rank, reverse=True)

    if not notes:
        answer = (
            f"项目「{project.name}」的项目留言板目前还没有已沉淀的经验记录。\n"
            "项目汇报人、跟进人、SRE 或管理员可以前往「项目留言板」页签新建架构、发布、排障或交接经验，支持上传图片与文档附件。"
        )
        _add_citation(
            citations,
            seen,
            user,
            ctype="project",
            title=f"{project.name} · 项目留言板",
            subtitle="前往查看或新建项目经验",
            route=f"/projects/{project.pk}?tab=board",
        )
    else:
        lines = [f"项目「{project.name}」留言板共检索到 {len(notes)} 条经验（置顶优先）："]
        for note in notes[:5]:
            cat_label = NOTE_CATEGORY_LABELS.get(note.category, note.category)
            pin_tag = "【置顶】" if note.pinned else ""
            att_suffix = _format_note_attachments(note)
            lines.append(
                f"- {pin_tag}[{cat_label}] {_clip(note.title, 60)}（作者：{_display_name(note.author)}）：{_clip(note.content, 120)}{att_suffix}"
            )
            att_names = _note_attachment_names(note)
            sub_parts = [project.name, cat_label]
            if note.pinned:
                sub_parts.append("置顶")
            if att_names:
                sub_parts.append(f"{len(att_names)}个附件")
            _add_citation(
                citations,
                seen,
                user,
                ctype="note",
                title=note.title,
                subtitle=" · ".join(sub_parts),
                route=f"/projects/{project.pk}?tab=board&noteId={note.pk}",
            )
        answer = "\n".join(lines)

    suggestions = [
        "快速了解这个项目",
        "这个项目有哪些逾期和风险？",
        "查看这个项目的最近总结",
        "怎么导出项目 Excel？",
    ]
    return answer, citations, suggestions


def _build_project_overview_answer(user, project, question):
    today = timezone.localdate()
    citations = []
    seen = set()

    is_events = bool(project.group_id and project.group.kind == "events")
    group_name = project.group.name if project.group_id else "未分组"
    status_label = PROJECT_STATUS_LABELS.get(project.status, project.status)
    if project.archived_at:
        status_label = f"{status_label}（已归档）"
    cycle = (
        f"{project.start_date.isoformat() if project.start_date else '未设'} ~ "
        f"{project.end_date.isoformat() if project.end_date else '未设'}"
    )
    followers = [_display_name(u) for u in project.followers.all()]
    follower_text = "、".join(followers[:6]) + (" 等" if len(followers) > 6 else "") if followers else "无"

    lines = [
        f"项目「{project.name}」概况（{'事件维护项目' if is_events else '普通项目'} · 分组：{group_name}）：",
        f"- 状态：{status_label} | 周期：{cycle}",
        f"- 汇报人：{_display_name(project.reporter)} | 跟进人：{follower_text}",
    ]
    if project.risk:
        lines.append(f"- 当前项目风险：{_clip(project.risk, 180)}")

    _add_citation(
        citations,
        seen,
        user,
        ctype="project",
        title=project.name,
        subtitle=f"{group_name} · {status_label}",
        route=f"/projects/{project.pk}",
    )

    if is_events:
        events = list(
            ProjectEvent.objects.filter(project=project)
            .select_related("incident", "recorder")
            .order_by("-occurred_at", "-updated_at", "-pk")[:5]
        )
        total_events = ProjectEvent.objects.filter(project=project).count()
        rem_tasks = list(
            RemediationTask.objects.filter(done=False)
            .filter(
                Q(remediation__manual_event__project=project)
                | Q(remediation__incident__projectevent__project=project)
            )
            .distinct()
            .select_related("assignee")
            .order_by("due_date", "pk")
        )
        overdue_rem = [t for t in rem_tasks if t.due_date and t.due_date < today]
        blocked_rem = [t for t in rem_tasks if t.block_reason]
        lines.append(
            f"- 生产事件与整改：共收录 {total_events} 起事件，未完成整改待办 {len(rem_tasks)} 项"
            f"（逾期 {len(overdue_rem)} 项、阻塞 {len(blocked_rem)} 项）。"
        )
        for ev in events[:3]:
            jira_tag = f"[{ev.incident.jira_key}] " if ev.incident_id and ev.incident.jira_key else ""
            rem = None
            if ev.incident_id:
                rem = EventRemediation.objects.filter(incident_id=ev.incident_id).first()
            else:
                rem = EventRemediation.objects.filter(manual_event=ev).first()
            plan_bits = []
            if rem and rem.short_plan:
                plan_bits.append(f"短期方案：{_clip(rem.short_plan, 50)}")
            if rem and rem.long_plan:
                plan_bits.append(f"长期方案：{_clip(rem.long_plan, 50)}")
            plan_suffix = f"（{'；'.join(plan_bits)}）" if plan_bits else ""
            lines.append(f"  · 事件：{jira_tag}{_clip(ev.title, 60)}{plan_suffix}")
            _add_citation(
                citations,
                seen,
                user,
                ctype="event",
                title=ev.title,
                subtitle=f"{project.name} · 生产事件",
                route=f"/projects/{project.pk}?tab=events&event={ev.pk}",
            )
        for t in (overdue_rem + blocked_rem)[:3]:
            reason = f"逾期 {(today - t.due_date).days} 天" if (t.due_date and t.due_date < today) else f"阻塞：{_clip(t.block_reason, 30)}"
            lines.append(f"  · 重点整改待办：{_clip(t.title, 60)}（{_display_name(t.assignee)}，{reason}）")
    else:
        milestones = list(Milestone.objects.filter(project=project, deleted=False).order_by("order", "pk"))
        todos = list(
            Todo.objects.filter(
                deleted=False,
                milestone__deleted=False,
                milestone__project=project,
            )
            .select_related("assignee", "milestone")
            .order_by("end_date", "pk")
        )
        open_todos = [t for t in todos if t.status != "done"]
        done_count = len(todos) - len(open_todos)
        overdue = [t for t in open_todos if t.end_date and t.end_date < today]
        blocked = [t for t in open_todos if t.block_reason]
        lines.append(
            f"- 里程碑与待办：{len(milestones)} 个里程碑，共 {len(todos)} 项待办（已完成 {done_count} / 未完成 {len(open_todos)}，"
            f"逾期 {len(overdue)} 项，阻塞 {len(blocked)} 项）。"
        )
        if overdue:
            lines.append("- 逾期待办：")
            for t in overdue[:3]:
                lines.append(
                    f"  · {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，逾期 {(today - t.end_date).days} 天）"
                )
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{project.name} · 逾期 {(today - t.end_date).days} 天",
                    route=f"/projects/{project.pk}?tab=milestones",
                )
        if blocked:
            lines.append("- 阻塞待办：")
            for t in blocked[:3]:
                lines.append(
                    f"  · {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，原因：{_clip(t.block_reason, 50)}）"
                )

    # Latest project summary
    latest_summary = (
        ProjectSummary.objects.filter(project=project)
        .order_by("-end_date", "-pk")
        .first()
    )
    if latest_summary:
        period = f"{latest_summary.start_date.isoformat()} ~ {latest_summary.end_date.isoformat()}"
        summary_bits = []
        if latest_summary.progress:
            summary_bits.append(f"进展：{_clip(latest_summary.progress, 100)}")
        if latest_summary.risk:
            summary_bits.append(f"风险：{_clip(latest_summary.risk, 100)}")
        lines.append(f"- 最近项目总结（{period}）：{'；'.join(summary_bits) or '已创建总结'}")
        _add_citation(
            citations,
            seen,
            user,
            ctype="summary",
            title=f"{project.name} · 项目总结",
            subtitle=f"周期 {period}",
            route=f"/projects/{project.pk}?tab=summaries",
        )

    # Pinned / latest project board notes
    notes_qs = _safe_note_queryset()
    notes = _eval_notes(notes_qs.filter(project=project) if notes_qs is not None else None, limit=3)
    if notes:
        lines.append("- 项目留言板精选（置顶/最新）：")
        for note in notes:
            cat_label = NOTE_CATEGORY_LABELS.get(note.category, note.category)
            pin = "【置顶】" if note.pinned else ""
            att_suffix = _format_note_attachments(note)
            lines.append(f"  · {pin}[{cat_label}] {_clip(note.title, 60)}：{_clip(note.content, 90)}{att_suffix}")
            _add_citation(
                citations,
                seen,
                user,
                ctype="note",
                title=note.title,
                subtitle=f"{project.name} · {cat_label}{' · 置顶' if note.pinned else ''}",
                route=f"/projects/{project.pk}?tab=board&noteId={note.pk}",
            )

    suggestions = [
        "查看项目留言板经验",
        "这个项目有哪些逾期和风险？",
        "怎么导出项目 Excel？",
        "我有哪些逾期或阻塞待办？",
    ]
    return "\n".join(lines), citations, suggestions


def _build_meeting_answer(user, meeting, question):
    citations = []
    seen = set()

    if meeting is not None:
        kind_label = MEETING_KIND_LABELS.get(meeting.kind, meeting.kind)
        status_label = "已作废" if meeting.voided_at else MEETING_STATUS_LABELS.get(meeting.status, meeting.status)
        period = f"{meeting.start_date.isoformat()} ~ {meeting.end_date.isoformat()}"
        lines = [
            f"会议「{meeting.title}」概况（{kind_label} · {status_label}）：",
            f"- 汇报周期：{period} | 主持人：{_display_name(meeting.host)}"
            + (f" | 地点：{_clip(meeting.place, 40)}" if meeting.place else ""),
        ]

        # Resolve agenda project names
        agenda_ids = []
        if isinstance(meeting.agenda, list):
            for item in meeting.agenda:
                if isinstance(item, int):
                    agenda_ids.append(item)
                elif isinstance(item, dict) and isinstance(item.get("project_id"), int):
                    agenda_ids.append(item["project_id"])
        if agenda_ids:
            proj_map = {
                p.pk: p
                for p in Project.objects.filter(pk__in=agenda_ids, deleted_at__isnull=True)
            }
            ordered = [proj_map[pid] for pid in agenda_ids if pid in proj_map]
            if ordered:
                lines.append(f"- 议程项目（{len(ordered)} 个）：" + "、".join(p.name for p in ordered[:8]))
                for p in ordered[:2]:
                    _add_citation(
                        citations,
                        seen,
                        user,
                        ctype="project",
                        title=p.name,
                        subtitle=f"议程项目 · {meeting.title}",
                        route=f"/projects/{p.pk}",
                    )

        conclusions = list(
            Conclusion.objects.filter(meeting=meeting, project__deleted_at__isnull=True)
            .exclude(text="")
            .select_related("project")[:5]
        )
        if conclusions:
            lines.append("- 已记录会议结论：")
            for c in conclusions:
                lines.append(f"  · [{c.project.name}] {_clip(c.text, 100)}")

        rev = (
            MinutesRevision.objects.filter(meeting=meeting)
            .order_by("-revision", "-pk")
            .first()
        )
        if rev:
            excerpt = ""
            if isinstance(rev.sections, list):
                bits = []
                for sec in rev.sections[:2]:
                    if isinstance(sec, dict):
                        heading = sec.get("heading") or ""
                        sec_lines = sec.get("lines") if isinstance(sec.get("lines"), list) else []
                        first_line = next((ln for ln in sec_lines if isinstance(ln, str) and ln.strip()), "")
                        if heading or first_line:
                            bits.append(f"{heading}：{_clip(first_line, 60)}" if first_line else heading)
                if bits:
                    excerpt = "；".join(bits)
            lines.append(
                f"- 最新纪要：第 {rev.revision} 版（{rev.edition}）"
                + (f" — {_clip(excerpt, 120)}" if excerpt else "，可前往会议纪要页查看或导出。")
            )
            _add_citation(
                citations,
                seen,
                user,
                ctype="meeting",
                title=f"{meeting.title} · 会议纪要",
                subtitle=f"第 {rev.revision} 版",
                route=f"/meetings/{meeting.pk}/minutes",
            )

        _add_citation(
            citations,
            seen,
            user,
            ctype="meeting",
            title=meeting.title,
            subtitle=f"{kind_label} · {status_label}",
            route=f"/meetings/{meeting.pk}",
        )
        suggestions = [
            "如何修订或导出会议纪要？",
            "会中主持人怎么代建 Jira？",
            "我有哪些逾期或阻塞待办？",
            "最近的会议有哪些？",
        ]
        return "\n".join(lines), citations, suggestions

    # List recent / ongoing meetings
    ongoing = list(
        Meeting.objects.filter(voided_at__isnull=True, status__in=("live", "locked"))
        .select_related("host")
        .order_by("-start_date", "-pk")[:5]
    )
    recent = list(
        Meeting.objects.filter(voided_at__isnull=True)
        .select_related("host")
        .order_by("-start_date", "-pk")[:6]
    )

    if not recent:
        lines = ["当前还没有未删除的有效会议记录。你可以前往「会议中心」创建新的周会、月会或专项会。"]
    else:
        lines = []
        if ongoing:
            lines.append(f"当前进行中 / 已锁定议程的会议（{len(ongoing)} 场）：")
            for m in ongoing:
                st = MEETING_STATUS_LABELS.get(m.status, m.status)
                lines.append(
                    f"- {m.title}（{MEETING_KIND_LABELS.get(m.kind, m.kind)} · {st} · 主持人：{_display_name(m.host)} · 周期 {m.start_date}~{m.end_date}）"
                )
        lines.append(f"\n最近会议列表（共展示 {len(recent)} 场）：")
        for m in recent:
            st = MEETING_STATUS_LABELS.get(m.status, m.status)
            lines.append(
                f"- {m.title}（{MEETING_KIND_LABELS.get(m.kind, m.kind)} · {st} · {m.start_date}~{m.end_date}）"
            )
            _add_citation(
                citations,
                seen,
                user,
                ctype="meeting",
                title=m.title,
                subtitle=f"{MEETING_KIND_LABELS.get(m.kind, m.kind)} · {st}",
                route=f"/meetings/{m.pk}/minutes" if m.status == "ended" else f"/meetings/{m.pk}",
            )

    _add_citation(
        citations,
        seen,
        user,
        ctype="meeting",
        title="会议中心",
        subtitle="查看全部会议、创建新会议或查看纪要",
        route="/meetings",
    )
    suggestions = [
        "怎么创建会议和准备汇报？",
        "如何修订或导出会议纪要？",
        "会中怎么投屏和代建 Jira？",
        "我有哪些逾期或阻塞待办？",
    ]
    return "\n".join(lines), citations, suggestions


def _match_manual_sections(question):
    sections = _load_manual_sections()
    terms = _extract_terms(question)
    q_low = question.lower()

    scored = []
    for sec in sections:
        score = _score_text(sec["body"], terms, sec["title"])
        for kw in sec.get("keywords", ()):
            if kw in q_low:
                score += 6
        # Boost specific common intents
        if any(k in q_low for k in ("jira", "导入", "导出", "模板", "待办", "里程碑")) and "项目与待办" in sec["title"]:
            score += 4
        if any(k in q_low for k in ("建会", "创建会议", "总结", "汇报", "作废")) and "会前准备" in sec["title"]:
            score += 4
        if any(k in q_low for k in ("投屏", "大屏", "锁定议程", "开始会议", "代建")) and "开会与投屏" in sec["title"]:
            score += 4
        if any(k in q_low for k in ("纪要", "归档", "修订")) and "纪要与归档" in sec["title"]:
            score += 4
        if any(k in q_low for k in ("事件", "采集", "整改", "补录")) and "生产事件" in sec["title"]:
            score += 4
        if any(k in q_low for k in ("推送", "提醒", "企微", "联系人", "机器人")) and ("推送" in sec["title"] or "提醒" in sec["title"]):
            score += 5
        if any(k in q_low for k in ("留言板", "经验", "交接", "排障", "置顶")) and "留言板" in sec["title"]:
            score += 6
        if any(k in q_low for k in ("权限", "人员", "分组", "授权", "pending", "登录")) and (
            "人员与权限" in sec["title"] or "登录与工作台" in sec["title"]
        ):
            score += 4
        if score > 0:
            scored.append((score, sec))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored


def _build_manual_answer(user, question, matched_sections):
    citations = []
    seen = set()
    q_low = question.lower()

    lines = ["根据《OPS 会议工具使用手册》，相关操作说明如下："]
    for _, sec in matched_sections[:2]:
        lines.append(f"\n【{sec['title']}】")
        paragraphs = [p.strip() for p in sec["body"].splitlines() if p.strip()]
        terms = _extract_terms(question)
        if len(paragraphs) > 3 and terms:
            ranked_p = sorted(
                enumerate(paragraphs),
                key=lambda item: _score_text(item[1], terms),
                reverse=True,
            )
            chosen_idx = sorted(i for i, _ in ranked_p[:3])
            paragraphs = [paragraphs[i] for i in chosen_idx]
        for p in paragraphs[:4]:
            lines.append(f"- {sanitize_text(p)}")
        _add_citation(
            citations,
            seen,
            user,
            ctype="manual",
            title=f"使用手册 · {sec['title']}",
            subtitle="点击打开完整使用手册",
            route="#manual",
        )

    # Helpful entry links (respecting role permissions!)
    if any(k in q_low for k in ("推送", "提醒", "企微", "联系人")):
        if manager(user):
            _add_citation(
                citations,
                seen,
                user,
                ctype="manual",
                title="消息推送管理",
                subtitle="配置项目总结或待办逾期企微提醒",
                route="/push",
            )
        else:
            lines.append("\n提示：「消息推送」与「提醒联系人」仅限系统管理员或系统 SRE 访问配置。")
    elif any(k in q_low for k in ("权限", "人员管理", "后台设置")) and manager(user):
        _add_citation(
            citations,
            seen,
            user,
            ctype="manual",
            title="后台设置",
            subtitle="管理人员、角色与项目分组",
            route="/settings",
        )
    elif any(k in q_low for k in ("待办", "jira", "模板", "导入")):
        _add_citation(
            citations,
            seen,
            user,
            ctype="todo",
            title="待办列表",
            subtitle="批量导入/导出待办或转建 Jira",
            route="/todos",
        )
    elif any(k in q_low for k in ("建会", "会议", "纪要")):
        _add_citation(
            citations,
            seen,
            user,
            ctype="meeting",
            title="会议中心",
            subtitle="创建会议、锁定议程与导出纪要",
            route="/meetings",
        )

    suggestions = [
        "我有哪些逾期或阻塞待办？",
        "怎么导出项目 Excel？",
        "最近的会议有哪些？",
        "待办逾期提醒怎么配置？" if manager(user) else "怎么使用项目留言板？",
    ]
    return "\n".join(lines), citations, suggestions


def _build_global_notes_answer(user, question):
    citations = []
    seen = set()
    terms = _extract_terms(question)
    qs = _safe_note_queryset()
    notes = _eval_notes(qs, limit=40)

    if terms:
        filtered = [
            n
            for n in notes
            if _score_text(f"{n.content} {' '.join(_note_attachment_names(n))}", terms, n.title) > 0
        ]
        if filtered:
            notes = sorted(
                filtered,
                key=lambda n: (
                    1 if n.pinned else 0,
                    _score_text(f"{n.content} {' '.join(_note_attachment_names(n))}", terms, n.title),
                ),
                reverse=True,
            )

    if not notes:
        answer = (
            "全站项目留言板暂无匹配的经验记录。\n"
            "你可以在任意项目详情页进入「项目留言板」页签查看或新增架构、发布、排障、交接类经验。"
        )
        _add_citation(
            citations,
            seen,
            user,
            ctype="project",
            title="项目管理",
            subtitle="选择项目后进入「项目留言板」",
            route="/projects",
        )
    else:
        lines = [f"为你检索到 {len(notes)} 条项目留言板经验（置顶优先）："]
        for note in notes[:5]:
            cat_label = NOTE_CATEGORY_LABELS.get(note.category, note.category)
            pin = "【置顶】" if note.pinned else ""
            att_suffix = _format_note_attachments(note)
            lines.append(
                f"- {pin}[{note.project.name} · {cat_label}] {_clip(note.title, 60)}：{_clip(note.content, 100)}{att_suffix}"
            )
            _add_citation(
                citations,
                seen,
                user,
                ctype="note",
                title=note.title,
                subtitle=f"{note.project.name} · {cat_label}{' · 置顶' if note.pinned else ''}",
                route=f"/projects/{note.project_id}?tab=board&noteId={note.pk}",
            )
        answer = "\n".join(lines)

    suggestions = [
        "怎么使用项目留言板？",
        "我有哪些逾期或阻塞待办？",
        "最近的会议有哪些？",
        "怎么导出项目 Excel？",
    ]
    return answer, citations, suggestions


def _build_fulltext_search_answer(user, question, *, project=None, meeting=None):
    terms = _extract_terms(question)
    citations = []
    seen = set()
    sections_out = []

    if terms:
        # 1. Manual sections
        manual_hits = _match_manual_sections(question)
        if manual_hits and manual_hits[0][0] >= 4:
            top_sec = manual_hits[0][1]
            sections_out.append(f"使用手册「{top_sec['title']}」：{_clip(top_sec['body'], 180)}")
            _add_citation(
                citations,
                seen,
                user,
                ctype="manual",
                title=f"使用手册 · {top_sec['title']}",
                subtitle="操作指南",
                route="#manual",
            )

        # 2. ProjectNote (including attachment filenames when available)
        note_qs = _safe_note_queryset()
        if note_qs is not None:
            nq = Q()
            has_att_rel = _project_note_attachment_model() is not None and hasattr(note_qs.model, "attachments")
            for t in terms[:6]:
                nq |= Q(title__icontains=t) | Q(content__icontains=t)
                if has_att_rel:
                    nq |= Q(attachments__filename__icontains=t)
            try:
                matched_notes = list(note_qs.filter(nq).distinct()[:4])
            except (OperationalError, ProgrammingError):
                nq_plain = Q()
                for t in terms[:6]:
                    nq_plain |= Q(title__icontains=t) | Q(content__icontains=t)
                matched_notes = _eval_notes(
                    _safe_note_queryset(prefetch_attachments=False).filter(nq_plain), limit=4
                )
            if matched_notes:
                note_lines = ["相关项目留言板经验："]
                for n in matched_notes[:3]:
                    cat_label = NOTE_CATEGORY_LABELS.get(n.category, n.category)
                    att_suffix = _format_note_attachments(n)
                    note_lines.append(
                        f"- [{n.project.name} · {cat_label}] {_clip(n.title, 60)}：{_clip(n.content, 90)}{att_suffix}"
                    )
                    _add_citation(
                        citations,
                        seen,
                        user,
                        ctype="note",
                        title=n.title,
                        subtitle=f"{n.project.name} · {cat_label}",
                        route=f"/projects/{n.project_id}?tab=board&noteId={n.pk}",
                    )
                sections_out.append("\n".join(note_lines))

        # 3. Projects
        pq = Q()
        for t in terms[:6]:
            pq |= Q(name__icontains=t) | Q(risk__icontains=t)
        matched_projects = list(
            Project.objects.filter(deleted_at__isnull=True)
            .filter(pq)
            .select_related("group", "reporter")[:4]
        )
        if matched_projects:
            p_lines = ["相关项目："]
            for p in matched_projects[:3]:
                p_lines.append(
                    f"- {p.name}（状态：{PROJECT_STATUS_LABELS.get(p.status, p.status)}，汇报人：{_display_name(p.reporter)}"
                    + (f"，风险：{_clip(p.risk, 60)}" if p.risk else "")
                    + "）"
                )
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="project",
                    title=p.name,
                    subtitle=f"{p.group.name if p.group_id else '未分组'} · {PROJECT_STATUS_LABELS.get(p.status, p.status)}",
                    route=f"/projects/{p.pk}",
                )
            sections_out.append("\n".join(p_lines))

        # 4. Milestones & Todos
        msq = Q()
        for t in terms[:6]:
            msq |= Q(title__icontains=t) | Q(description__icontains=t)
        matched_milestones = list(
            Milestone.objects.filter(deleted=False, project__deleted_at__isnull=True)
            .filter(msq)
            .select_related("project")
            .order_by("-pk")[:3]
        )
        if matched_milestones:
            ms_lines = ["相关里程碑："]
            for ms in matched_milestones[:2]:
                ms_lines.append(f"- [{ms.project.name}] {_clip(ms.title, 60)}")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="project",
                    title=f"{ms.project.name} · {ms.title}",
                    subtitle="里程碑",
                    route=f"/projects/{ms.project_id}?tab=milestones",
                )
            sections_out.append("\n".join(ms_lines))

        tq = Q()
        for t in terms[:6]:
            tq |= Q(title__icontains=t) | Q(description__icontains=t) | Q(block_reason__icontains=t) | Q(jira_key__icontains=t)
        matched_todos = list(
            Todo.objects.filter(
                deleted=False,
                milestone__deleted=False,
                milestone__project__deleted_at__isnull=True,
            )
            .filter(tq)
            .select_related("milestone__project", "assignee")
            .order_by("-pk")[:4]
        )
        if matched_todos:
            t_lines = ["相关待办："]
            for t in matched_todos[:3]:
                proj = t.milestone.project
                t_lines.append(f"- [{proj.name}] {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，状态：{t.status}）")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{proj.name} · {_display_name(t.assignee)}",
                    route=f"/projects/{proj.pk}?tab=milestones",
                )
            sections_out.append("\n".join(t_lines))

        # 5. Summaries
        sq = Q()
        for t in terms[:6]:
            sq |= Q(progress__icontains=t) | Q(risk__icontains=t)
        matched_summaries = list(
            ProjectSummary.objects.filter(project__deleted_at__isnull=True)
            .filter(sq)
            .select_related("project")
            .order_by("-end_date", "-pk")[:3]
        )
        if matched_summaries:
            s_lines = ["相关项目总结："]
            for s in matched_summaries[:2]:
                s_lines.append(
                    f"- [{s.project.name} {s.start_date}~{s.end_date}] {_clip(s.progress or s.risk, 100)}"
                )
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="summary",
                    title=f"{s.project.name} · 项目总结",
                    subtitle=f"{s.start_date}~{s.end_date}",
                    route=f"/projects/{s.project_id}?tab=summaries",
                )
            sections_out.append("\n".join(s_lines))

        # 6. Events & Remediations
        eq = Q()
        for t in terms[:6]:
            eq |= (
                Q(title__icontains=t)
                | Q(description__icontains=t)
                | Q(incident__jira_key__icontains=t)
                | Q(private_remediation__short_plan__icontains=t)
                | Q(private_remediation__long_plan__icontains=t)
                | Q(incident__remediation__short_plan__icontains=t)
                | Q(incident__remediation__long_plan__icontains=t)
            )
        matched_events = list(
            ProjectEvent.objects.filter(project__deleted_at__isnull=True, project__group__kind="events")
            .filter(eq)
            .distinct()
            .select_related("project", "incident")
            .order_by("-updated_at", "-pk")[:3]
        )
        if matched_events:
            e_lines = ["相关生产事件："]
            for ev in matched_events[:2]:
                e_lines.append(f"- [{ev.project.name}] {_clip(ev.title, 60)}：{_clip(ev.description, 80)}")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="event",
                    title=ev.title,
                    subtitle=f"{ev.project.name} · 生产事件",
                    route=f"/projects/{ev.project_id}?tab=events&event={ev.pk}",
                )
            sections_out.append("\n".join(e_lines))

        rtq = Q()
        for t in terms[:6]:
            rtq |= Q(title__icontains=t) | Q(block_reason__icontains=t)
        matched_rtasks = list(
            _visible_remediation_tasks().filter(rtq)
            .select_related("assignee", "remediation__manual_event__project")
            .order_by("-pk")[:3]
        )
        if matched_rtasks:
            r_lines = ["相关事件整改待办："]
            for rt in matched_rtasks[:2]:
                ev = rt.remediation.manual_event
                if ev is None and rt.remediation.incident_id:
                    ev = (
                        ProjectEvent.objects.filter(
                            incident_id=rt.remediation.incident_id,
                            project__deleted_at__isnull=True,
                            project__group__kind="events",
                        )
                        .select_related("project")
                        .first()
                    )
                proj_name = ev.project.name if ev else "事件项目"
                r_lines.append(f"- [{proj_name}] {_clip(rt.title, 60)}（跟进人：{_display_name(rt.assignee)}）")
                if ev:
                    _add_citation(
                        citations,
                        seen,
                        user,
                        ctype="event",
                        title=rt.title,
                        subtitle=f"{proj_name} · 整改待办",
                        route=f"/projects/{ev.project_id}?tab=events&event={ev.pk}",
                    )
            sections_out.append("\n".join(r_lines))

        # 7. Meetings
        mq = Q()
        for t in terms[:6]:
            mq |= Q(title__icontains=t) | Q(place__icontains=t)
        matched_meetings = list(
            Meeting.objects.filter(voided_at__isnull=True).filter(mq).order_by("-start_date", "-pk")[:3]
        )
        if matched_meetings:
            m_lines = ["相关会议："]
            for m in matched_meetings[:2]:
                m_lines.append(f"- {m.title}（{m.start_date}~{m.end_date}）")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="meeting",
                    title=m.title,
                    subtitle=f"{MEETING_KIND_LABELS.get(m.kind, m.kind)} · {MEETING_STATUS_LABELS.get(m.status, m.status)}",
                    route=f"/meetings/{m.pk}",
                )
            sections_out.append("\n".join(m_lines))

    if sections_out:
        answer = "在站内知识库中为你检索到以下相关内容：\n\n" + "\n\n".join(sections_out)
    else:
        answer = (
            "暂未在站内项目、留言板、待办、会议或使用手册中直接匹配到相关记录。\n"
            "你可以尝试：\n"
            "- 询问你的个人待办（如「我有哪些逾期或阻塞待办？」）\n"
            "- 在项目页询问「快速了解这个项目」或「查看项目留言板经验」\n"
            "- 询问工具操作方法（如「怎么把待办转 Jira？」「怎么创建会议？」）"
        )
        _add_citation(
            citations,
            seen,
            user,
            ctype="manual",
            title="OPS 会议工具使用手册",
            subtitle="浏览完整功能操作说明",
            route="#manual",
        )

    suggestions = _default_suggestions(user, project=project, meeting=meeting)
    return answer, citations, suggestions


def _offline_answer(user, question, context):
    """Run Mode A offline retrieval + intent routing. Strictly read-only & sanitized."""
    ctx_project, named_project, ctx_meeting = _resolve_context(context, question)
    target_project = named_project or ctx_project
    q_low = question.lower()

    # 0. Security & privacy guardrail
    if _is_sensitive_request(question):
        return {
            "answer": (
                "工具助手为只读知识问答服务，严格遵循安全与隐私规范：\n"
                "- 不检索也不输出手机号、邮箱、登录密码、API Key、环境变量等敏感信息；\n"
                "- 不接入审计日志数据。\n"
                "如需查询操作方法或业务项目/待办/会议/留言板信息，可以直接向我提问。"
            ),
            "mode": "offline",
            "fallback_notice": "",
            "citations": [],
            "suggestions": _default_suggestions(user, project=ctx_project, meeting=ctx_meeting),
            "_sensitive_refusal": True,
        }

    has_filename_ext = bool(_FILENAME_EXT_RE.search(q_low))
    is_howto = not has_filename_ext and any(
        k in q_low for k in ("怎么", "如何", "怎样", "教程", "使用手册", "在哪", "哪里", "能不能", "支不支持", "规则", "配置")
    )

    # 1. My todos / overdue / blocked / pending Jira
    my_todo_intent = (
        not is_howto
        and any(k in q_low for k in ("我的待办", "我有哪些", "我负责", "待我处理", "我的逾期", "我的阻塞", "我逾期", "待转 jira", "待转jira", "未转 jira", "未转jira"))
    ) or (
        not is_howto
        and "我" in q_low
        and any(k in q_low for k in ("待办", "逾期", "阻塞", "任务", "整改"))
        and not any(k in q_low for k in ("这个项目", "当前项目", "本项目"))
    )
    if my_todo_intent:
        ans, cites, sugg = _build_my_todos_answer(user, question)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # 2. Target project board notes / overview / risks / summaries / events
    if target_project is not None and not is_howto:
        asks_notes = any(
            k in q_low
            for k in ("留言板", "经验", "交接", "排障", "架构", "发布经验", "置顶", "笔记", "沉淀", "附件", "文档", "截图", "图片", "资料")
        )
        asks_overview = any(
            k in q_low
            for k in ("这个项目", "当前项目", "本项目", "快速了解", "速览", "概况", "风险", "逾期", "阻塞", "总结", "事件", "整改", "进度", "里程碑", "待办", "了解")
        ) or (named_project is not None)
        if asks_notes and not any(k in q_low for k in ("快速了解", "概况", "速览")):
            ans, cites, sugg = _build_project_notes_answer(user, target_project, question)
            return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}
        if asks_overview:
            ans, cites, sugg = _build_project_overview_answer(user, target_project, question)
            return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # 3. Context meeting or recent meetings query (when not asking how-to)
    asks_meeting = not is_howto and (
        (ctx_meeting is not None and any(k in q_low for k in ("本场", "这场", "这个会议", "当前会议", "议程", "结论", "纪要", "总结", "概况")))
        or any(k in q_low for k in ("最近会议", "最近的会议", "进行中会议", "进行中的会议", "有哪些会议", "会议列表", "会议纪要"))
    )
    if asks_meeting:
        ans, cites, sugg = _build_meeting_answer(user, ctx_meeting, question)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # 4. Global project notes / experience query (not how-to)
    if not is_howto and any(k in q_low for k in ("留言板", "项目经验", "排障经验", "交接必读")):
        ans, cites, sugg = _build_global_notes_answer(user, question)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # 5. Tool how-to / manual sections
    manual_hits = _match_manual_sections(question)
    if is_howto and manual_hits:
        ans, cites, sugg = _build_manual_answer(user, question, manual_hits)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # Also route strong manual-only operational questions without explicit "怎么"
    if (
        not has_filename_ext
        and manual_hits
        and manual_hits[0][0] >= 6
        and any(
            k in q_low
            for k in ("使用手册", "转 jira", "转jira", "批量导入", "下载模板", "投屏", "企微", "推送", "权限", "归档", "作废", "修订纪要", "手动采集")
        )
    ):
        ans, cites, sugg = _build_manual_answer(user, question, manual_hits)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}

    # 6. General full-text search fallback across all knowledge sources
    ans, cites, sugg = _build_fulltext_search_answer(
        user, question, project=ctx_project, meeting=ctx_meeting
    )
    return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites, "suggestions": sugg}


def _call_intranet_llm(cfg, *, question, offline_answer, citations, history):
    """Call intranet OpenAI-compatible chat completions endpoint with strict timeouts & no redirects."""
    cite_lines = [f"- [{c['type']}] {c['title']}（{c['subtitle']}）" for c in citations]
    system_prompt = (
        "你是 OPS 会议工具的站内只读工具助手。请严格依据提供的站内检索上下文用简洁中文回答用户问题。"
        "禁止编造未出现的数据；禁止输出任何手机号、邮箱、密码、密钥、环境变量或审计日志。"
    )
    messages = [{"role": "system", "content": system_prompt}]
    for item in history[-6:]:
        messages.append(
            {
                "role": item["role"],
                "content": _clip(item["content"], 400),
            }
        )
    context_block = sanitize_text(offline_answer)
    if cite_lines:
        context_block += "\n\n相关来源：\n" + "\n".join(cite_lines)
    messages.append(
        {
            "role": "user",
            "content": f"以下是已脱敏且符合当前用户权限的站内检索结果：\n{context_block}\n\n用户问题：{sanitize_text(question)}",
        }
    )

    model_name = _probe_first_model(cfg)
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.2,
    }
    headers = {
        "Content-Type": "application/json",
        "Connection": "close",
    }
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    req = Request(
        cfg["url"],
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=cfg["timeout"]) as response:
        status = getattr(response, "status", 200)
        raw = response.read(524289)
        if not (200 <= status < 300) or len(raw) > 524288:
            raise ValueError("unexpected llm status or response size")
        body = json.loads(raw.decode("utf-8"))

    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("empty llm choices")
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("empty llm content")
    return sanitize_text(content.strip())


def _parse_context(raw):
    if raw is None:
        return {}
    require(isinstance(raw, dict), "context 应为对象")
    result = {}
    if "route" in raw and raw["route"] is not None:
        require(isinstance(raw["route"], str) and len(raw["route"]) <= 200, "context.route 格式不正确")
        result["route"] = raw["route"].strip()
    if "project_id" in raw and raw["project_id"] is not None:
        result["project_id"] = integer(raw["project_id"], "context.project_id")
    if "meeting_id" in raw and raw["meeting_id"] is not None:
        result["meeting_id"] = integer(raw["meeting_id"], "context.meeting_id")
    return result


def _parse_history(raw):
    if raw is None:
        return []
    require(isinstance(raw, list) and len(raw) <= 30, "history 应为列表且不超过 30 条")
    parsed = []
    for item in raw:
        require(isinstance(item, dict), "history 项应为对象")
        role = item.get("role")
        require(role in ("user", "assistant"), "history.role 取值无效")
        content = item.get("content")
        require(isinstance(content, str) and len(content) <= 10000, "history.content 格式不正确")
        text = content.strip()
        if text:
            parsed.append({"role": role, "content": text[:2000]})
    return parsed[-8:]


@endpoint("GET")
def config(request, data):
    permit(request.user.is_active)
    enabled = bool(llm_config())
    return {
        "llm_enabled": enabled,
        "model_label": "内网大模型增强" if enabled else "本地离线知识引擎",
    }


@endpoint("POST")
def ask(request, data):
    permit(request.user.is_active)
    question = text_field(data, "question", limit=500, required=True)
    context = _parse_context(data.get("context"))
    history = _parse_history(data.get("history"))

    offline = _offline_answer(request.user, question, context)
    is_refusal = offline.pop("_sensitive_refusal", False)

    cfg = llm_config()
    if cfg and not is_refusal:
        try:
            enhanced = _call_intranet_llm(
                cfg,
                question=question,
                offline_answer=offline["answer"],
                citations=offline["citations"],
                history=history,
            )
            return {
                "answer": enhanced,
                "mode": "llm",
                "fallback_notice": "",
                "citations": offline["citations"],
                "suggestions": offline["suggestions"],
            }
        except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError, KeyError, TypeError):
            return {
                "answer": offline["answer"],
                "mode": "offline",
                "fallback_notice": FALLBACK_NOTICE,
                "citations": offline["citations"],
                "suggestions": offline["suggestions"],
            }

    return {
        "answer": offline["answer"],
        "mode": "offline",
        "fallback_notice": "",
        "citations": offline["citations"],
        "suggestions": offline["suggestions"],
    }
