"""Read-only site answers and general conversation in one assistant."""

from copy import copy
from datetime import timedelta
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.db.models import Prefetch, Q
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache

from . import models as ops_models
from . import assistant_navigation, assistant_security, assistant_settings, model_selection
from .http import Problem, endpoint, integer, manager, permit, positive_query_int, require, text_field
from .jira_client import NoRedirect
from .model_transport import request_completion
from .models import (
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
from .notes import NOTE_CATEGORY_LABELS, filter_notes, matching_jira_notes, note_rows
from .read import meeting_projects
from .remediation import case_of, events_query, visible_tasks

FALLBACK_NOTICE = "已保留站内检索结果"
MANUAL_TITLE = "项目主线使用手册"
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
    "draft": "筹备中",
    "locked": "已锁定议程",
    "live": "进行中",
    "ended": "已结束",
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

_MANUAL_TOPICS = {
    "工具简介": ("工具介绍", "工具简介", "第一次使用"),
    "登录与工作台": ("登录", "工作台", "等待授权", "问题反馈", "头像"),
    "待办列表": ("完成日期", "工作周期", "截止日期", "无排期", "上月完成", "个人待办", "待办筛选"),
    "项目管理": ("创建项目", "新建项目", "我负责的", "项目导出", "导出项目"),
    "待办导入与导出": ("导入待办", "导出待办", "待办模板"),
    "转 Jira": ("转jira", "代建jira", "建jira", "系统id"),
    "生产事件": ("采集", "补录", "生产事件"),
    "事件整改": ("整改方案", "整改待办", "重新打开"),
    "项目留言板": ("留言板", "发布经验", "新建经验", "交接资料", "置顶", "附件"),
    "经验知识库": ("知识库", "收藏经验", "经验起草", "多条经验", "单条经验"),
    "项目总结": ("项目总结", "项目周期总结", "项目汇报草稿", "项目ai总结"),
    "模型配置": ("选模型", "选择模型", "切换模型", "模型配置", "模型接入", "接入模型", "模型管理", "默认模型"),
    "我的默认模型与 AI 管理": ("选模型", "选择模型", "切换模型", "模型配置", "模型接入", "接入模型", "模型管理", "默认模型", "ai管理"),
    "会议中心": ("建会", "创建会议", "作废", "提交汇报"),
    "会议结论跟踪": ("关联已有", "会议结论", "生成待办"),
    "主持与汇报": ("锁定议程", "开始会议", "结束会议"),
    "OPS 大屏": ("投屏", "大屏", "汇报模式"),
    "会议纪要": ("纪要", "修订纪要", "km版"),
    "项目时间线": ("时间线",),
    "归档管理": ("归档", "恢复项目", "回收站"),
    "消息推送": ("推送", "逾期提醒", "临期提醒", "企微", "提醒联系人", "机器人"),
    "后台设置": ("人员管理", "分组", "授权", "人员权限", "jira同步"),
    "运行状态": ("排查编号", "运行状态", "失败原因"),
    "AI 写作": ("ai写作", "生成预览", "润色"),
}

_SUPPLEMENTAL_MANUAL_SECTIONS = [
    {
        "title": "项目留言板",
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
        "title": "消息推送",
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
_ISSUE_KEY_RE = re.compile(r"\b[a-z]\w*-\d+\b", re.ASCII | re.I)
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


def llm_config(user=None, model_id="", *, scene="assistant", action="ask"):
    return model_selection.resolve(user, model_id, scene=scene, action=action)


def deployment_config():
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


def _open_gateway(cfg, req, timeout):
    if cfg.get("managed"):
        from .model_gateway import open_managed
        return open_managed(req, timeout)
    try:
        return build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=timeout)
    except HTTPError as exc:
        from .model_gateway import _classify_http_error
        with exc:
            exc.gateway_code, exc.retry_after = _classify_http_error(exc.code, exc)
        raise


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
        with _open_gateway(cfg, req, probe_timeout) as response:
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
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError, KeyError, TypeError, RecursionError):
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
    """Mask PII (mobile numbers, emails), real IPv4s, credentials, and configured secret env values."""
    return assistant_security.sanitize_text(text)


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
            elif current_title and not line.startswith("### "):
                # The web guide uses bold step titles, callouts and FAQ headings.
                # Only plain instructions should be returned as evidence.
                current_lines.append(re.sub(r"^(?:\d+\. |[->] )", "", line).replace("**", ""))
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


def _todo_route(project_id, milestone_id, todo_id):
    return f"/projects/{project_id}?tab=milestones&ms={milestone_id}&todo_id={todo_id}"


def _add_citation(citations, seen, user, *, ctype, title, subtitle, route):
    if ctype not in VALID_CITATION_TYPES or len(citations) >= 12:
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
    return assistant_security.is_sensitive_request(question)


def _business_change_request(question):
    return assistant_security.is_business_change_request(question)


def _quarterly_question(question):
    text = re.sub(r"\s+", "", question.lower())
    if any(word in text for word in ("quarterly", "季报", "私稿")):
        return True
    return bool(re.search(r"季度|[一二三四1-4]季|q[1-4]", text)) and any(
        word in text for word in ("总结", "小结", "草稿", "定稿", "导出", "版本", "历史", "修订", "报告", "依据", "成果")
    )


def _draft_help(question):
    return any(word in question for word in ("我的草稿", "带入新建", "私存草稿", "个人草稿"))


def _private_report_question(question):
    q = (question or "").lower()
    if _draft_help(question):
        return True
    if any(word in q for word in ("工作总结中心", "work-summaries", "工作总结草稿", "工作总结历史", "私稿")):
        return True
    if "个人总结" in q and any(
        word in q for word in ("在哪", "哪里", "怎么", "如何", "手写", "手动", "失败", "超时", "限流", "草稿", "历史", "保存", "入口", "编辑")
    ):
        return True
    return False


def _resolve_context(context, question, history=()):
    project = None
    meeting = None

    route = context.get("route") or ""
    project_id = context.get("project_id")
    meeting_id = context.get("meeting_id")

    if project_id is None and isinstance(route, str):
        m = _PROJECT_ROUTE_RE.match(route)
        if m:
            project_id = positive_query_int(m.group(1), "context.project_id")
    if meeting_id is None and isinstance(route, str):
        m = _MEETING_ROUTE_RE.match(route)
        if m:
            meeting_id = positive_query_int(m.group(1), "context.meeting_id")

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
            Meeting.objects.filter(pk=meeting_id, voided_at__isnull=True)
            .select_related("host")
            .first()
        )

    # Re-resolve names against current projects. Never reuse prior generated answers as business facts.
    named_project = None
    candidates = list(Project.objects.values_list("pk", "name"))
    candidates.sort(key=lambda row: len(row[1]), reverse=True)
    prompts = [question]
    if not project_id and not meeting_id and any(word in question for word in ("这个项目", "该项目", "刚才的项目", "它的")):
        prompts.extend(item["content"] for item in reversed(history) if item["role"] == "user")
    for prompt in prompts:
        # The product name in the standard weekly prompt is not a project selector.
        lowered = re.sub(r"本周\s*ops\s*会议", "本周会议", prompt.lower())
        # Ticket numbers such as OPS-123 must not select a project called OPS.
        ticketless = re.sub(r"[a-z][a-z0-9_]*-\d+", "", lowered)
        matched = next((name for _, name in candidates if len(name) >= 2 and (
            name.lower() in ticketless or "-" in name and name.lower() in lowered
        )), None)
        if not matched:
            continue
        ids = [pid for pid, name in candidates if name.lower() == matched.lower()]
        if project and project.pk in ids:
            named_project = project
            break
        if len(ids) == 1:
            named_project = (
                Project.objects.filter(pk=ids[0]).select_related("reporter", "group")
                .prefetch_related(Prefetch("followers", queryset=Person.objects.only("id", "username", "first_name")))
                .first()
            )
        else:
            # A handover cannot silently select the first of several projects with the same name.
            project = None
        break

    return project, named_project, meeting


def _build_project_notes_answer(user, project, question):
    citations = []
    seen = set()
    qs = _safe_note_queryset()
    asks_attachments = any(k in question for k in ("文档", "附件", "截图", "图片", "资料"))
    if qs is not None:
        qs = qs.filter(project=project)
        if "置顶" in question:
            qs = qs.filter(pinned=True)
        for code, label in NOTE_CATEGORY_LABELS.items():
            if label[:2] in question or code in question.lower():
                qs = qs.filter(category=code)
                break
        if asks_attachments and _project_note_attachment_model() is not None:
            qs = qs.filter(attachments__isnull=False).distinct()
    notes = _eval_notes(qs, limit=5)

    if not notes:
        answer = (
            f"项目「{project.name}」的项目留言板未找到符合条件的经验记录。\n"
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
        lines = [f"项目「{project.name}」留言板置顶优先列出 {len(notes)} 条匹配经验。"]
        for note in notes:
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
            events_query().filter(project=project)
            .order_by("-occurred_at", "-updated_at", "-pk")
        )
        total_events = len(events)
        stage_counts = {"draft": 0, "sre_approved": 0, "ai_checked": 0, "published": 0}
        for ev in events:
            rem = case_of(ev)
            st = (rem.report_stage if rem and rem.report_stage else "draft")
            stage_counts[st] = stage_counts.get(st, 0) + 1
        all_rem_tasks = list(
            RemediationTask.objects.filter(
                Q(remediation__manual_event__project=project)
                | Q(remediation__incident__projectevent__project=project)
            )
            .distinct()
            .select_related("assignee")
            .order_by("due_date", "pk")
        )
        rem_tasks = [t for t in all_rem_tasks if not t.done]
        done_rem = len(all_rem_tasks) - len(rem_tasks)
        rate_rem = round((done_rem / len(all_rem_tasks)) * 100) if all_rem_tasks else 0
        soon_end = today + timedelta(days=3)
        overdue_rem = [t for t in rem_tasks if t.due_date and t.due_date < today]
        due_soon_rem = [t for t in rem_tasks if t.due_date and today <= t.due_date <= soon_end]
        blocked_rem = [t for t in rem_tasks if t.block_reason]
        unscheduled_rem = [t for t in rem_tasks if not t.due_date]
        health_tag = "🔴 需立即干预" if (overdue_rem or blocked_rem) else ("🟡 重点关注" if due_soon_rem else "🟢 运行平稳")
        lines.append(f"- 健康态势：{health_tag}")
        lines.append(
            f"- 生产事件与报告闭环：共收录 {total_events} 起事件（正式输出报告 {stage_counts['published']} 起，"
            f"待 SRE 群体评审 {stage_counts['ai_checked']} 起，草稿/人工复核中 {stage_counts['draft'] + stage_counts['sre_approved']} 起）。"
        )
        lines.append(
            f"- 整改待办统计：待办共 {len(all_rem_tasks)} 项（已完成 {done_rem} 项 / 完成率 {rate_rem}% / 未完成 {len(rem_tasks)} 项）；"
            f"其中临期（3日内）{len(due_soon_rem)} 项、逾期 {len(overdue_rem)} 项、阻塞 {len(blocked_rem)} 项"
            + (f"、未排期 {len(unscheduled_rem)} 项。" if unscheduled_rem else "。")
        )
        for ev in events[:3]:
            jira_tag = f"[{ev.incident.jira_key}] " if ev.incident_id and ev.incident.jira_key else ""
            rem = case_of(ev)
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
        priority = sorted(rem_tasks, key=lambda t: (
            not (t.due_date and t.due_date < today), not t.block_reason,
            not (t.due_date and today <= t.due_date <= soon_end), t.due_date is None,
        ))
        for t in priority[:4]:
            if t.due_date and t.due_date < today:
                reason = f"逾期 {(today - t.due_date).days} 天"
            elif t.block_reason:
                reason = f"阻塞：{_clip(t.block_reason, 30)}"
            elif t.due_date and today <= t.due_date <= soon_end:
                reason = f"临期（截止 {t.due_date}）"
            else:
                reason = f"截止 {t.due_date}" if t.due_date else "未排期"
            lines.append(f"  · 重点整改待办：{_clip(t.title, 60)}（{_display_name(t.assignee)}，{reason}）")
        action_tips = []
        if overdue_rem:
            action_tips.append(f"优先闭环 {len(overdue_rem)} 项逾期整改任务")
        if due_soon_rem:
            action_tips.append(f"提前核对 {len(due_soon_rem)} 项 3 日内临期整改交付")
        if stage_counts["draft"] + stage_counts["sre_approved"] + stage_counts["ai_checked"] > 0:
            action_tips.append("推进未发布事件的报告复核、AI 质检与 SRE 群体评审")
        if action_tips:
            lines.append(f"- 行动建议：{'；'.join(action_tips)}。")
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
        soon_end = today + timedelta(days=3)
        open_todos = [t for t in todos if t.status != "done"]
        done_count = len(todos) - len(open_todos)
        rate_pct = round((done_count / len(todos)) * 100) if todos else 0
        overdue = [t for t in open_todos if t.end_date and t.end_date < today]
        due_soon_todos = [t for t in open_todos if t.end_date and today <= t.end_date <= soon_end]
        blocked = [t for t in open_todos if t.block_reason]
        unscheduled = [t for t in open_todos if not t.end_date]

        by_ms = {}
        for t in todos:
            by_ms.setdefault(t.milestone_id, []).append(t)
        ms_done = ms_overdue = ms_due_soon = 0
        ms_details = []
        for m in milestones:
            m_todos = by_ms.get(m.pk, [])
            m_done_cnt = sum(1 for t in m_todos if t.status == "done")
            m_open_cnt = len(m_todos) - m_done_cnt
            m_is_done = bool(m_todos) and m_open_cnt == 0
            m_is_late = (not m_is_done) and (
                (m.end_date and m.end_date < today) or any(t.status != "done" and t.end_date and t.end_date < today for t in m_todos)
            )
            m_is_soon = (not m_is_done) and (not m_is_late) and bool(m.end_date and today <= m.end_date <= soon_end)
            if m_is_done:
                ms_done += 1
            elif m_is_late:
                ms_overdue += 1
            elif m_is_soon:
                ms_due_soon += 1
            if not m_is_done:
                m_tag = "已逾期" if m_is_late else ("临期" if m_is_soon else "进行中")
                m_due = f"，截止 {m.end_date}" if m.end_date else ""
                ms_details.append(f"  · [{m_tag}] {_clip(m.title, 40)}（完成 {m_done_cnt}/{len(m_todos)}{m_due}）")

        health_tag = (
            "🔴 高风险（存在逾期/阻塞）" if (overdue or blocked)
            else ("🟡 需关注（存在临期事项）" if (due_soon_todos or ms_due_soon or project.risk)
                  else "🟢 健康推进")
        )
        lines.append(f"- 健康态势：{health_tag}")
        lines.append(
            f"- 里程碑统计：共 {len(milestones)} 个里程碑（已完成 {ms_done} 个、进行中 {len(milestones) - ms_done} 个，"
            f"其中临期（3日内）{ms_due_soon} 个、逾期/含逾期任务 {ms_overdue} 个）。"
        )
        lines.append(
            f"- 里程碑与待办：待办共 {len(todos)} 项（已完成 {done_count} 项 / 完成率 {rate_pct}% / 未完成 {len(open_todos)} 项）；"
            f"其中临期（3日内）{len(due_soon_todos)} 项、逾期 {len(overdue)} 项、阻塞 {len(blocked)} 项"
            + (f"、未排期 {len(unscheduled)} 项。" if unscheduled else "。")
        )
        if ms_details:
            lines.append("- 进行中里程碑进度：")
            lines.extend(ms_details[:4])
        if overdue:
            lines.append("- 逾期待办（优先纠偏）：")
            for t in overdue[:4]:
                lines.append(
                    f"  · {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，截止 {t.end_date}，逾期 {(today - t.end_date).days} 天）"
                )
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{project.name} · 逾期 {(today - t.end_date).days} 天",
                    route=_todo_route(project.pk, t.milestone_id, t.pk),
                )
        if due_soon_todos:
            lines.append("- 临期待办（3日内到期）：")
            for t in due_soon_todos[:4]:
                left = (t.end_date - today).days
                left_label = "今日到期" if left == 0 else f"{left} 天后到期"
                lines.append(
                    f"  · {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，截止 {t.end_date}，{left_label}）"
                )
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{project.name} · {left_label}",
                    route=_todo_route(project.pk, t.milestone_id, t.pk),
                )
        if blocked:
            lines.append("- 阻塞待办（需协助解阻）：")
            for t in blocked[:3]:
                lines.append(
                    f"  · {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，原因：{_clip(t.block_reason, 50)}）"
                )

        if not overdue and not due_soon_todos and not blocked and open_todos:
            lines.append("- 近期重点待办：")
            for t in sorted(open_todos, key=lambda item: item.end_date is None)[:3]:
                when = f"截止 {t.end_date}" if t.end_date else "未排期"
                lines.append(f"  · {_clip(t.title, 60)}（{_display_name(t.assignee)}，{when}）")
                _add_citation(citations, seen, user, ctype="todo", title=t.title,
                              subtitle=f"{project.name} · {when}",
                              route=_todo_route(project.pk, t.milestone_id, t.pk))

        action_tips = []
        if blocked:
            action_tips.append(f"优先协调解除 {len(blocked)} 项阻塞待办")
        if overdue:
            action_tips.append(f"立即跟进 {len(overdue)} 项逾期待办并更新计划交付日")
        if due_soon_todos:
            action_tips.append(f"提前核对未来 3 天内到期的 {len(due_soon_todos)} 项临期任务验收条件")
        if unscheduled:
            action_tips.append(f"为 {len(unscheduled)} 项未排期待办补充截止时间以利节奏把控")
        if not action_tips:
            action_tips.append("项目当前节奏健康，建议持续按里程碑推进并及时记录项目周期总结")
        lines.append(f"- 行动建议：{'；'.join(action_tips)}。")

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


def _meeting_agenda(meeting):
    if meeting.status == "ended":
        snapshot = meeting.snapshot if isinstance(meeting.snapshot, dict) else {}
        projects = snapshot.get("projects")
        if not isinstance(projects, list):
            return None
        return [p for p in projects if isinstance(p, dict) and isinstance(p.get("name"), str)]
    # Older live meetings can store an ID instead of a duration-bearing agenda row.
    current = copy(meeting)
    current.agenda = [
        {"project_id": item, "minutes": 5} if type(item) is int else item
        for item in meeting.agenda
    ]
    return meeting_projects(current)


def _meeting_minutes(meeting, question, context):
    edition = context.get("edition")
    number = context.get("revision")
    requested = "km" if "km" in question.lower() else "execution" if "执行版" in question else None
    if requested:
        if edition and requested != edition:
            number = None
        edition = requested
    revisions = MinutesRevision.objects.filter(meeting=meeting)
    if edition or number:
        revisions = revisions.filter(edition=edition or "execution")
    if number:
        revisions = revisions.filter(revision=number)
    # Execution and KM revisions have independent counters.
    revision = revisions.order_by("-revision" if edition else "-at", "-pk").first()
    excerpt = []
    if revision:
        edition, number = revision.edition, revision.revision
        for section in revision.sections[:2]:
            if not isinstance(section, dict):
                continue
            heading = section.get("heading", "")
            lines = section.get("lines") or []
            first_line = next((line for line in lines if isinstance(line, str) and line.strip()), "")
            excerpt.append(f"{heading}　{_clip(first_line, 60)}" if first_line else heading)
    elif number and number != 1:
        return f"未找到指定的第 {number} 版纪要。", None
    elif meeting.status == "ended" and isinstance(meeting.snapshot, dict):
        # The original v1 is generated from the frozen snapshot until the first manual edit.
        edition, number = edition or "execution", 1
    else:
        return "", None
    label = "KM 版" if edition == "km" else "执行版"
    subtitle = f"{label}纪要 · 第 {number} 版"
    route = f"/meetings/{meeting.pk}/minutes"
    if edition == "km" or context.get("edition") or context.get("revision") or number > 1:
        route += f"?edition={edition}&revision={number}"
    description = subtitle + ("　" + _clip("；".join(excerpt), 140) if excerpt else "")
    return description, (subtitle, route)


def _build_meeting_answer(user, meeting, question, context):
    citations = []
    seen = set()

    if meeting is not None:
        kind_label = MEETING_KIND_LABELS.get(meeting.kind, meeting.kind)
        status_label = MEETING_STATUS_LABELS.get(meeting.status, meeting.status)
        period = f"{meeting.start_date.isoformat()} 至 {meeting.end_date.isoformat()}"
        frozen = meeting.snapshot if meeting.status == "ended" and isinstance(meeting.snapshot, dict) else {}
        title = frozen.get("title") or meeting.title
        place = frozen.get("place", meeting.place)
        host = frozen.get("host") or _display_name(meeting.host)
        lines = [
            f"会议「{title}」（{kind_label} · {status_label}）",
            f"- 汇报周期　{period} | 主持人　{host}" + (f" | 地点　{_clip(place, 40)}" if place else ""),
        ]
        projects = _meeting_agenda(meeting)
        if projects is None:
            lines.append("- 缺少正式会议快照，无法核实当时的议程和结论。")
        elif projects:
            lines.append(f"- 议程项目（{len(projects)} 个）　" + "、".join(p["name"] for p in projects[:8]))
            conclusions = []
            for project in projects:
                report = project.get("report")
                if isinstance(report, dict) and report.get("conclusion"):
                    conclusions.append(f"- [{project['name']}] {_clip(report['conclusion'], 100)}")
            if conclusions:
                lines.append("已记录会议结论")
                lines.extend(conclusions[:5])
            if meeting.status != "ended":
                for project in projects[:2]:
                    _add_citation(
                        citations, seen, user, ctype="project", title=project["name"],
                        subtitle=f"议程项目 · {title}", route=f"/projects/{project['id']}",
                    )

        if projects is not None:
            description, reference = _meeting_minutes(meeting, question, context)
            if description:
                lines.append(f"- {description}")
            if reference:
                subtitle, route = reference
                _add_citation(
                    citations, seen, user, ctype="meeting", title=f"{title} · 会议纪要",
                    subtitle=subtitle, route=route,
                )
        _add_citation(
            citations, seen, user, ctype="meeting", title=title, subtitle=f"{kind_label} · {status_label}",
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
    compact = re.sub(r"\s+", "", q_low)

    scored = []
    for sec in sections:
        score = _score_text(sec["body"], terms, sec["title"])
        for kw in sec.get("keywords", ()):
            if kw in q_low:
                score += 6
        if any(phrase in compact for phrase in _MANUAL_TOPICS.get(sec["title"], ())):
            score += 14
        if score > 0:
            scored.append((score, sec))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored


def _build_manual_answer(user, question, matched_sections):
    citations = []
    seen = set()
    q_low = question.lower()

    lines = [f"以下步骤来自《{MANUAL_TITLE}》。"]
    for score, sec in matched_sections[:2]:
        if score * 3 < matched_sections[0][0]:
            break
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
            subtitle="查看操作演示和详细说明",
            route="#manual",
        )

    # Helpful entry links (respecting role permissions!)
    if matched_sections and matched_sections[0][1]["title"] in ("模型配置", "我的默认模型与 AI 管理"):
        _add_citation(
            citations, seen, user, ctype="manual", title="模型配置",
            subtitle="设置个人默认模型或管理模型接入" if manager(user) else "选择个人默认模型",
            route="/models",
        )
    elif any(k in q_low for k in ("推送", "提醒", "企微", "联系人")):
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


def _build_global_notes_answer(user, question, project=None):
    citations = []
    seen = set()
    filters = {}
    if "收藏" in question:
        filters["favorite"] = "1"
    if "置顶" in question:
        filters["pinned"] = "1"
    keyword = question.replace(project.name, "") if project else question
    tag = re.search(r"(?:标签[：:\s]*|#)(.+)", keyword)
    category_text = keyword[:tag.start()] if tag else keyword
    for code, label in NOTE_CATEGORY_LABELS.items():
        if label in category_text and (code != "other" or re.search(r"其他(?:分类|类|\s|[？?。]|$)", category_text)):
            filters["category"] = code
            keyword = re.sub(re.escape(label) + r"(?:分类|类)?", "", keyword, count=1)
            break
    if tag:
        value = tag.group(1).strip(" #「」？?。")
        filters["tag" if len(value) <= 24 else "q"] = value[:200]
    else:
        keyword = re.sub(
            r"这个项目|本项目|当前项目|该项目|项目留言板|留言板|知识库[里中]?|项目经验|"
            r"我(?:的)?收藏(?:的)?|我有哪些|有哪些|哪些|帮我|搜索|查询|查找|查看|列出|收藏|置顶|经验",
            "", keyword,
        ).strip(" 「」？?。的，、：:")
        if keyword:
            filters["q"] = keyword[:200]
    rows = note_rows(user)
    if project:
        rows = rows.filter(project=project)
        filters["project_id"] = str(project.pk)
    notes = _eval_notes(filter_notes(rows, filters, cross_project=True), limit=5)
    # Carry the structured filters to the same screen without copying user prose into URLs.
    query = urlencode({key: value for key, value in filters.items()
                       if key != "q" and value and sanitize_text(value) == value})
    _add_citation(
        citations, seen, user, ctype="note", title="经验知识库",
        subtitle="按项目、标签和个人收藏筛选", route="/knowledge" + ("?" + query if query else ""),
    )
    scope = "我的收藏" if "favorite" in filters else "经验知识库"
    if not notes:
        answer = f"{scope}中暂无匹配的项目经验。可在知识库调整关键词、项目或标签后重新搜索。"
    else:
        lines = [f"{scope}中置顶优先列出 {len(notes)} 条匹配记录。"]
        for note in notes:
            cat_label = NOTE_CATEGORY_LABELS.get(note.category, note.category)
            pin = "【置顶】" if note.pinned else ""
            att_suffix = _format_note_attachments(note)
            tags = "、".join(getattr(getattr(note, "metadata", None), "tags", []))
            lines.append(
                f"- {pin}[{note.project.name} · {cat_label}] {_clip(note.title, 60)}　{_clip(note.content, 100)}{att_suffix}"
                + (f"　标签　{_clip(tags, 60)}" if tags else "")
            )
            _add_citation(
                citations, seen, user, ctype="note", title=note.title,
                subtitle=f"{note.project.name} · {cat_label}",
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


def _build_fulltext_search_answer(user, question, *, project=None, meeting=None, exact=False):
    terms = [question] if exact else _extract_terms(question)
    citations = []
    seen = set()
    sections_out = []

    scored_sections = []
    if terms:
        # 1. Manual sections
        manual_hits = [] if exact or _ISSUE_KEY_RE.search(question) else _match_manual_sections(question)
        if manual_hits and manual_hits[0][0] >= 4:
            top_score, top_sec = manual_hits[0]
            scored_sections.append((top_score, f"使用手册「{top_sec['title']}」：{_clip(top_sec['body'], 180)}"))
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
                nq |= Q(title__icontains=t) | Q(content__icontains=t) | Q(metadata__tags__icontains=t)
                if has_att_rel:
                    nq |= Q(attachments__filename__icontains=t)
                if re.fullmatch(r"[a-z][a-z0-9_]*-\d+", t):
                    nq |= Q(pk__in=matching_jira_notes(note_qs, t))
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
                top_note_score = 0
                for n in matched_notes[:3]:
                    cat_label = NOTE_CATEGORY_LABELS.get(n.category, n.category)
                    att_suffix = _format_note_attachments(n)
                    top_note_score = max(top_note_score, _score_text(n.content, terms, n.title) + (2 if n.pinned else 0))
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
                scored_sections.append((top_note_score + 2, "\n".join(note_lines)))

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
            top_p_score = 0
            for p in matched_projects[:3]:
                top_p_score = max(top_p_score, _score_text(p.risk, terms, p.name) + 3)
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
            scored_sections.append((top_p_score, "\n".join(p_lines)))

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
            top_ms_score = 0
            for ms in matched_milestones[:2]:
                top_ms_score = max(top_ms_score, _score_text(ms.description, terms, ms.title))
                ms_lines.append(f"- [{ms.project.name}] {_clip(ms.title, 60)}")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="project",
                    title=f"{ms.project.name} · {ms.title}",
                    subtitle="里程碑",
                    route=f"/projects/{ms.project_id}?tab=milestones&ms={ms.pk}",
                )
            scored_sections.append((top_ms_score, "\n".join(ms_lines)))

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
            top_t_score = 0
            for t in matched_todos[:3]:
                proj = t.milestone.project
                jira_bonus = 12 if (t.jira_key and t.jira_key.lower() in question.lower()) else 0
                top_t_score = max(top_t_score, _score_text(f"{t.description} {t.block_reason}", terms, t.title) + jira_bonus)
                t_lines.append(f"- [{proj.name}] {_clip(t.title, 60)}（跟进人：{_display_name(t.assignee)}，状态：{t.status}）")
                _add_citation(
                    citations,
                    seen,
                    user,
                    ctype="todo",
                    title=t.title,
                    subtitle=f"{proj.name} · {_display_name(t.assignee)}",
                    route=_todo_route(proj.pk, t.milestone_id, t.pk),
                )
            scored_sections.append((top_t_score, "\n".join(t_lines)))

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
            top_s_score = 0
            for s in matched_summaries[:2]:
                top_s_score = max(top_s_score, _score_text(f"{s.progress} {s.risk}", terms, s.project.name))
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
            scored_sections.append((top_s_score, "\n".join(s_lines)))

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
            top_e_score = 0
            for ev in matched_events[:2]:
                jira_key = ev.incident.jira_key if ev.incident_id else ""
                jira_bonus = 12 if (jira_key and jira_key.lower() in question.lower()) else 0
                top_e_score = max(top_e_score, _score_text(ev.description, terms, ev.title) + jira_bonus)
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
            scored_sections.append((top_e_score, "\n".join(e_lines)))

        rtq = Q()
        for t in terms[:6]:
            rtq |= Q(title__icontains=t) | Q(block_reason__icontains=t)
        matched_rtasks = list(
            visible_tasks().filter(rtq)
            .select_related("assignee", "remediation__manual_event__project")
            .order_by("-pk")[:3]
        )
        if matched_rtasks:
            r_lines = ["相关事件整改待办："]
            top_r_score = 0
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
                top_r_score = max(top_r_score, _score_text(rt.block_reason, terms, rt.title))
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
            scored_sections.append((top_r_score, "\n".join(r_lines)))

        # 7. Meetings
        mq = Q()
        for t in terms[:6]:
            mq |= Q(title__icontains=t) | Q(place__icontains=t)
        matched_meetings = list(
            Meeting.objects.filter(voided_at__isnull=True).filter(mq).order_by("-start_date", "-pk")[:3]
        )
        if matched_meetings:
            m_lines = ["相关会议："]
            top_m_score = 0
            for m in matched_meetings[:2]:
                top_m_score = max(top_m_score, _score_text(m.place, terms, m.title))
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
            scored_sections.append((top_m_score, "\n".join(m_lines)))

    scored_sections.sort(key=lambda pair: pair[0], reverse=True)
    sections_out = [text for _, text in scored_sections]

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
            title=MANUAL_TITLE,
            subtitle="浏览完整功能操作说明",
            route="#manual",
        )

    suggestions = _default_suggestions(user, project=project, meeting=meeting)
    return answer, citations, suggestions


def _navigation_answer(user, topic, context, question):
    project_id = meeting_id = None
    if topic in ("经验知识库", "项目留言板", "项目总结", "项目时间线", "会议纪要"):
        current, named, meeting = _resolve_context(context, question)
        project_id = (named or current).pk if named or current else None
        if meeting and meeting.status == "ended":
            meeting_id = meeting.pk
    route, answer = assistant_navigation.directions(topic, project_id=project_id, meeting_id=meeting_id)
    citations, seen = [], set()
    if _safe_route(route, user) == route:
        title = {"/projects": "项目管理", "/meetings": "会议中心", "/workbench": "工作台"}.get(route, topic)
        _add_citation(citations, seen, user, ctype="manual", title=title, subtitle="打开" + title, route=route)
        if topic == "经验知识库":
            _add_citation(citations, seen, user, ctype="project",
                          title="当前项目留言板" if project_id else "项目管理", subtitle="在项目留言板查看本项目经验",
                          route=f"/projects/{project_id}?tab=board" if project_id else "/projects")
    else:
        answer = f"「{topic}」仅限系统管理员或系统 SRE 访问。你可以先查看使用手册中的操作说明。"
    _add_citation(citations, seen, user, ctype="manual", title="使用手册 · " + topic,
                  subtitle="查看操作说明", route="#manual")
    return {"answer": answer, "mode": "offline", "citations": citations, "fallback_notice": "",
            "suggestions": ["怎么发布经验？", "如何用知识库的多条经验起草？"] if topic == "经验知识库" else [],
            "_navigation": topic}


def _site_question(question, context):
    """Decide before resolving page data. An open project by itself is not a search request."""
    from .assistant_reports import report_topic
    from .assistant_workload import intent

    q = question.lower().strip()
    if (assistant_navigation.destination(q, ()) or intent(q) or report_topic(q) or _ISSUE_KEY_RE.search(q)
            or any(word in q for topic in ("模型配置", "经验知识库") for word in _MANUAL_TOPICS[topic])):
        return True
    if re.search(r"站内|本系统|系统里|本工具|(?:本|这|这次|这个|当前|上次|该)(?:场|项目|会议)|我的待办", q):
        return True
    # Asking for a sample meeting invitation or a programming project is a writing task.
    if re.search(r"开场白|主持词|发言稿|邀请函|通知范文|写.*(?:示例|范文|脚手架)|讲个笑话|天气预报", q):
        return False
    if _FILENAME_EXT_RE.search(q):
        return True
    if any(word in q for word in (
        "使用手册", "工具助手", "查找", "搜索", "搜一下", "检索", "工具简介", "工具介绍",
        "问题反馈", "等待授权", "完成日期", "临期提醒", "消息推送", "管理分析", "排查编号", "发布经验",
        "项目", "待办", "跟进人", "汇报人", "里程碑", "逾期", "整改", "生产事件", "留言板",
        "知识库", "会议", "纪要", "议程", "周会", "例会", "任务负载", "故障记录", "排障经验",
        "工作台", "后台设置", "运行状态", "模型配置", "提醒联系人", "人员管理", "企微",
        "手动采集", "批量导入", "投屏", "大屏", "待我处理", "我负责", "我跟进", "我的任务", "待转",
    )):
        return True
    if re.search(r"转\s*jira|ai\s*写作|建会|交接材料|谁负责|谁跟进|有哪些风险|进度如何|配置.*提醒|设置.*推送", q):
        return True
    if context.get("project_id") or _PROJECT_ROUTE_RE.match(context.get("route", "")):
        if re.fullmatch(r"(?:看看|查看|了解|快速了解|有什么|有哪些)?"
                        r"(?:风险|进度|概况|速览|阻塞|交接|架构|附件|经验|总结|事件|排障)[呢吗？?。]*", q):
            return True
    if context.get("meeting_id") or _MEETING_ROUTE_RE.match(context.get("route", "")):
        if any(word in q for word in ("结论", "纪要", "议题", "会后", "参会", "遗留")):
            return True
    return False


def _offline_answer(user, question, context, history=(), *, allow_chat=False, chat_history=()):
    """Run Mode A offline retrieval + intent routing. Strictly read-only & sanitized."""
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
            "suggestions": _default_suggestions(user),
            "_sensitive_refusal": True,
        }

    if _draft_help(question):
        return {
            "answer": "在「项目总结」「项目留言板」或「经验知识库」点「保存为我的草稿」。"
                      "下次打开对应模块的「我的草稿」，点「继续编辑」或「带入新建」。"
                      "草稿只有本人可见，保存到项目或发布经验仍需你确认。"
                      "个人工作总结请在「工作总结」的「历史总结与草稿」查找。",
            "mode": "offline", "fallback_notice": "", "_sensitive_refusal": True,
            "citations": [
                {"type": "project", "title": "项目总结", "subtitle": "查看我的项目总结草稿",
                 "route": "/projects?tab=summaries"},
                {"type": "knowledge", "title": "经验知识库", "subtitle": "查看我的经验草稿", "route": "/knowledge"},
                {"type": "summary", "title": "工作总结", "subtitle": "历史总结与草稿", "route": "/work-summaries"},
            ],
            "suggestions": _default_suggestions(user),
        }
    if _private_report_question(question) and not _quarterly_question(question):
        if any(term in q_low for term in ("失败", "超时", "手写", "手动", "自己写", "无法生成", "限流")):
            answer = ("可以手写。在「工作总结」选好范围和日期，选「按记录整理」再点「按记录生成」。"
                      "AI 调用失败时可直接编辑按记录整理的内容，再点「保存草稿」。单段润色失败会保留原文。"
                      "如果模型已停用，系统会自动回退全站默认，也可随时改选「按记录整理」。网站断网时，恢复连接后再保存。")
        else:
            answer = ("在「工作总结」选择范围和周期，点「AI 生成总结」或「按记录生成」，也可从「历史总结与草稿」继续编辑。"
                      "个人总结仅本人可见。选「季报」可查看季度版本，项目季报按当前项目权限共享。")
        return {
            "answer": answer, "mode": "offline", "fallback_notice": "",
            "citations": [{"type": "summary", "title": "工作总结", "subtitle": "周期总结与本人历史",
                           "route": "/work-summaries"}],
            "suggestions": _default_suggestions(user), "_sensitive_refusal": True,
        }
    if _quarterly_question(question):
        return {
            "answer": "请打开「工作总结」，选择个人或项目，再选「季报」和对应的年度、季度。个人总结仅本人可见，项目季报按当前项目权限查看。"
                      "历史版本、修订和导出都在该页面办理。",
            "mode": "offline", "fallback_notice": "",
            "citations": [{"type": "summary", "title": "季度总结", "subtitle": "个人与项目季度总结",
                           "route": "/quarterly"}],
            "suggestions": _default_suggestions(user), "_sensitive_refusal": True,
        }

    if _business_change_request(question):
        return {
            "answer": "工具助手只读查询，未修改任何记录，也没有发送通知。请打开对应的项目或待办，核对后自行确认操作。",
            "mode": "offline", "fallback_notice": "", "_sensitive_refusal": True,
            "citations": [{"type": "project", "title": "项目管理", "subtitle": "选择对应项目", "route": "/projects"},
                          {"type": "todo", "title": "待办列表", "subtitle": "查看待办与整改任务", "route": "/todos"}],
            "suggestions": ["全部项目进展", "我有哪些逾期待办？", "怎么把待办转 Jira？"],
        }

    destination = assistant_navigation.destination(question, chat_history or history)
    if destination:
        return _navigation_answer(user, destination, context, question)
    keyword = assistant_navigation.knowledge_search(question, chat_history or history)
    if keyword:
        question = "知识库 搜索 " + keyword
        q_low = question.lower()

    if allow_chat and not _site_question(question, context):
        # Preserve exact, bare keyword searches. Never attach fuzzy manual matches to casual chat.
        term = question.strip()
        if (re.fullmatch(r"[\w.-]{3,36}", term)
                and not re.search(r"^(?:你|我|请|帮|给|说|写|讲|聊|再|继续|谢谢|你好|早上好|晚上好|hello|hey|hi)|[呢吗吧啊呀嘛]$", q_low)):
            ans, cites, sugg = _build_fulltext_search_answer(user, term, exact=True)
            if any(c["type"] != "manual" for c in cites):
                return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "",
                        "citations": cites, "suggestions": sugg}
        return None

    ctx_project, named_project, ctx_meeting = _resolve_context(context, question, history)
    has_filename_ext = bool(_FILENAME_EXT_RE.search(q_low))
    intent = q_low.replace(named_project.name.lower(), "") if named_project else q_low
    is_howto = not has_filename_ext and any(
        k in intent for k in ("怎么", "如何", "怎样", "教程", "使用手册", "工具介绍", "工具简介", "在哪", "哪里", "能不能", "支不支持", "规则", "配置")
    )
    focused = any(word in question for word in ("这个项目", "当前项目", "本项目", "该项目", "此项目"))
    # The old short buttons are contextual. A whole business question has its own scope.
    shorthand = re.fullmatch(r"(?:看看|查看|了解|快速了解|有什么|有哪些)?"
                             r"(?:风险|进度|概况|速览|阻塞|交接|架构|附件|经验|总结|事件|排障|项目留言板经验)[呢吗？?。]*", q_low)
    target_project = named_project or (ctx_project if focused or shorthand else None)
    from . import assistant_workload

    workload = assistant_workload.intent(intent)
    if workload:
        return assistant_workload.answer(user, question, workload, context,
                                         target_project if focused else named_project, focused=focused)
    if assistant_workload.ACROSS_PROJECTS.search(q_low):
        target_project = named_project = None
        question = assistant_workload.ACROSS_PROJECTS.sub("", question)
    if focused and not target_project and not is_howto:
        return {
            "answer": "未找到当前有效项目，请打开项目详情或提供项目全名。",
            "mode": "offline", "fallback_notice": "", "_sensitive_refusal": True,
            "citations": [{"type": "project", "title": "项目管理", "subtitle": "查看有效项目", "route": "/projects"}],
            "suggestions": _default_suggestions(user),
        }

    if not is_howto:
        from . import assistant_reports

        topic = assistant_reports.report_topic(q_low)
        if topic:
            project = target_project if focused else named_project
            if topic == "handover" and not project and not focused:
                project = ctx_project
            answer, citations = assistant_reports.answer(topic, user, question, project)
            return {
                "answer": sanitize_text(answer), "mode": "offline", "fallback_notice": "",
                "citations": citations, "_computed": True,
                "_focus": {"tool": topic, "report": topic, "project": project.pk if project else None},
                "suggestions": ["今天有哪些需要重点关注的项目？", "上周会议安排的工作还有哪些没完成？",
                                "哪些整改任务已经逾期？", "帮我整理本周 OPS 会议汇报材料。"],
            }

    if not is_howto and ("知识库" in q_low or "收藏" in q_low and any(k in q_low for k in ("经验", "笔记", "留言"))):
        ans, cites, sugg = _build_global_notes_answer(user, question, target_project if focused else named_project)
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites,
                "suggestions": sugg, "_computed": True}

    # 1. My todos / overdue / blocked / pending Jira
    my_todo_intent = (
        not is_howto
        and any(k in q_low for k in ("我的待办", "我的任务", "我有哪些", "我负责", "我跟进", "待我处理",
                                      "我的逾期", "我的阻塞", "我逾期", "待转 jira", "待转jira", "未转 jira", "未转jira"))
    ) or (
        not is_howto
        and "我" in q_low
        and any(k in q_low for k in ("待办", "逾期", "阻塞", "任务", "整改"))
        and not any(k in q_low for k in ("这个项目", "当前项目", "本项目"))
    )
    if my_todo_intent:
        focus = {}
        ans, cites = assistant_reports.answer("personal", user, question, target_project if focused else named_project,
                                             focus=focus)
        sugg = [
            "怎么把待办转 Jira？", "怎么批量导入或导出待办？", "最近的会议有哪些？",
            "待办逾期提醒怎么配置？" if manager(user) else "怎么使用项目留言板？",
        ]
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites,
                "suggestions": sugg, "_computed": True, "_focus": focus}

    # Give an explicit meeting request precedence over names that also match a live project.
    meeting_page = context.get("meeting_id") or _MEETING_ROUTE_RE.match(context.get("route", ""))
    current_meeting = meeting_page and not named_project and (
        any(word in q_low for word in ("本场", "这场", "这个会议", "当前会议", "本次会议", "这次会"))
        or re.fullmatch(r"(?:会议)?(?:议程|结论|纪要|总结|概况)[呢吗？?。]*", q_low)
    )
    recent_meetings = any(
        word in q_low for word in ("最近会议", "最近的会议", "进行中会议", "进行中的会议", "有哪些会议", "会议列表")
    )
    if not is_howto and (current_meeting or recent_meetings or "会议纪要" in q_low):
        if current_meeting and not ctx_meeting:
            return {
                "answer": "未找到当前有效会议，请在会议中心核对。", "mode": "offline", "fallback_notice": "",
                "citations": [{"type": "meeting", "title": "会议中心", "subtitle": "查看有效会议", "route": "/meetings"}],
                "suggestions": _default_suggestions(user), "_sensitive_refusal": True,
            }
        ans, cites, sugg = _build_meeting_answer(user, ctx_meeting if current_meeting else None, question, context)
        ids = [ctx_meeting.pk] if current_meeting else [
            int(c["route"].split("/")[2]) for c in cites if c["route"].startswith("/meetings/")]
        return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites,
                "suggestions": sugg, "_computed": True,
                "_focus": {"tool": "meeting" if current_meeting else "meetings", "meetings": ids}}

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
            return {"answer": sanitize_text(ans), "mode": "offline", "fallback_notice": "", "citations": cites,
                    "suggestions": sugg, "_focus": {"tool": "project", "project": target_project.pk}}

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


def _chat_completion(cfg, messages, *, probe=False):
    return sanitize_text(request_completion(cfg, messages, probe=probe))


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
    if "note_id" in raw and raw["note_id"] is not None:
        result["note_id"] = integer(raw["note_id"], "context.note_id")
    if "list_ref_index" in raw and raw["list_ref_index"] is not None:
        result["list_ref_index"] = integer(raw["list_ref_index"], "context.list_ref_index")
    route = result.get("route", "")
    if "todo_filters" in raw:
        from .assistant_workload import parse_filters
        require(route == "/todos", "仅待办列表可携带待办筛选")
        result["todo_filters"] = parse_filters(raw["todo_filters"])
    params = {}
    if re.match(r"^/meetings/[1-9]\d*/minutes\?", route):
        params = parse_qs(route.partition("?")[2].partition("#")[0])
    edition = raw.get("edition")
    if edition is None:
        edition = params.get("edition", [None])[0]
    if edition is not None:
        require(edition in ("execution", "km"), "context.edition 取值无效")
        result["edition"] = edition
    if raw.get("revision") is not None:
        result["revision"] = integer(raw["revision"], "context.revision")
    elif "revision" in params:
        result["revision"] = positive_query_int(params["revision"][0], "context.revision")
    return result


def _chat_signature(user, cfg, question, answer, *, evidence=""):
    """Bind history to its owner, model endpoint, revision and live references."""
    if not cfg:
        return ""
    payload = json.dumps([
        user.pk, user.role, evidence,
        cfg.get("revision", ""),
        cfg.get("model_id", ""),
        cfg.get("model", ""),
        cfg.get("url", ""),
        question,
        answer[:2000].rstrip(),
    ])
    return salted_hmac("ops.assistant.chat.v4", payload, algorithm="sha256").hexdigest()


def _validate_history(raw):
    if raw is None:
        return
    require(isinstance(raw, list) and len(raw) <= 30, "history 应为列表且不超过 30 条")
    for item in raw:
        require(isinstance(item, dict), "history 项应为对象")
        role = item.get("role")
        require(role in ("user", "assistant"), "history.role 取值无效")
        content = item.get("content")
        require(isinstance(content, str) and len(content) <= 10000, "history.content 格式不正确")


def _offline_history(raw):
    """Unverified browser history is used for offline navigation hints only."""
    site = []
    pending = None
    for item in raw or []:
        text = item["content"].strip()
        if not text or _quarterly_question(text) or _private_report_question(text) or _is_sensitive_request(text):
            pending = None
        elif item["role"] == "user":
            pending = text
        elif pending is not None:
            if item.get("kind") != "chat" and "chat_signature" not in item:
                topic = assistant_navigation.destination(pending[:500], site[-8:])
                site.extend([{"role": "user", "content": pending[:2000], "navigation": topic},
                             {"role": "assistant", "content": text[:2000]}])
            pending = None
    if pending is not None:
        site.append({"role": "user", "content": pending[:2000]})
    return site[-8:]


@never_cache
@endpoint("GET POST")
def config(request, data):
    permit(request.user.is_active)
    return model_selection.public_config(request, data)


def _private_left_draft_guidance(user, private_page):
    page_label = "季度总结" if private_page == "quarterly" else "工作总结"
    route = "/quarterly" if private_page == "quarterly" else "/work-summaries"
    return {
        "kind": "site",
        "mode": "offline",
        "fallback_notice": "",
        "answer": (
            f"为保护你的个人隐私，工具助手不会自动读取或发送左侧「{page_label}」的未发布草稿。\n"
            f"如果你想改写或润色左侧某一段文字，可以直接点击该段落旁的「AI 改写 / 润色」按钮；"
            f"也可以在这里继续向我查询公开项目、待办、会议或咨询通用技术问题。"
        ),
        "citations": [{"type": "summary", "title": f"使用左侧{page_label}段落改写", "subtitle": "仅针对你主动选中的段落改写", "route": route}],
        "suggestions": ["最近有新增的经验贴吗？", "我有哪些逾期待办？", "全部项目进展"],
        "model_id": "local",
    }


def _execute_ask(request, data):
    from . import assistant_loop

    return assistant_loop.run_assistant_turn(request, data)


def _sse_event(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _ask_stream(request):
    from django.http import JsonResponse
    from . import assistant_loop

    try:
        require(request.method == "POST", "请求方法不支持", 405)
        require(request.user.is_authenticated, "请先登录", 401)
        permit(request.user.effective_role in ("admin", "sre", "member") and request.user.is_active)
        try:
            data = json.loads(request.body or b"{}")
        except (ValueError, UnicodeError):
            raise Problem("无效的 JSON")
        require(isinstance(data, dict), "请求体应为对象")
        text_field(data, "question", limit=500, required=True)
        _parse_context(data.get("context"))
        _validate_history(data.get("history"))
        selection = data.get("model_id", "")
        if selection and selection != "local":
            llm_config(request.user, selection)
    except Problem as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)

    def stream_body():
        """Stream progress immediately and release answer fragments only after verification."""
        result = None
        try:
            for ev_kind, ev_val in assistant_loop.iter_assistant_turn(request, data):
                if ev_kind == "stage":
                    yield _sse_event("stage", {"text": ev_val})
                elif ev_kind == "result":
                    result = ev_val
        except Problem as exc:
            yield _sse_event("error", {"error": str(exc), "status": exc.status})
            return
        except Exception:
            yield _sse_event("error", {"error": "服务暂时异常，请稍后重试", "status": 500})
            return

        if not isinstance(result, dict):
            yield _sse_event("error", {"error": "服务未返回有效结果，请重试", "status": 500})
            return

        answer_text = result.get("answer", "") or ""
        streamed_any = False
        if answer_text:
            for i in range(0, len(answer_text), 48):
                chunk = answer_text[i:i + 48]
                streamed_any = True
                yield _sse_event("delta", {"text": chunk})

        meta = {
            k: result[k]
            for k in (
                "kind", "mode", "model_id", "model_label", "agent", "list_meta",
                "fallback_notice", "failure_detail", "reference", "context_token",
                "chat_signature", "suggestions",
            )
            if k in result
        }
        yield _sse_event("meta", meta)
        if result.get("citations"):
            yield _sse_event("citations", {"citations": result["citations"]})
        if result.get("draft"):
            yield _sse_event("draft", {"draft": result["draft"]})
        yield _sse_event("done", {"answer": answer_text, "streamed": streamed_any, "result": result})

    resp = StreamingHttpResponse(stream_body(), content_type="text/event-stream; charset=utf-8")
    resp["Cache-Control"] = "no-cache, no-store"
    resp["X-Accel-Buffering"] = "no"
    return resp


@never_cache
@endpoint("POST")
def _ask_json(request, data):
    return _execute_ask(request, data)


@never_cache
def ask(request):
    accept = (request.headers.get("Accept") or "").lower()
    if request.method == "POST" and "text/event-stream" in accept:
        return _ask_stream(request)
    return _ask_json(request)
