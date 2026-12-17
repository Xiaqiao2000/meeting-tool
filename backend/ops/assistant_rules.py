"""Site-specific rules for tool selection, separate from model credentials."""
from copy import deepcopy
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from .assistant_settings import lock_settings, require_manager
from .http import Problem, endpoint, require, text_field
from .models import Audit
from .site_files import private_path, site_signing_key, write_private

DOCUMENTS = ("agent", "business")
MAX_HISTORY = 10
MAX_BYTES = 80 * 1024 * MAX_HISTORY
PREVIOUS_TOOLS = (
    "", "personal_summary", "notes", "note", "related", "projects", "project", "tasks", "task", "mine",
    "meetings", "meeting", "events", "milestones", "risks", "weekly", "load",
    "stale", "repeated", "search", "summary", "todo_draft", "analyze",
)
CONFLICT = "规则已被其他窗口修改，请重新加载后再操作"
BROKEN = "无法读取工具助手规则，请核对规则文件、目录权限和站点密钥"
NOT_WRITABLE = "无法保存工具助手规则，请核对目录权限和站点密钥"

_SNAPSHOT_CACHE = {"key": None, "value": None}


def invalidate_cache():
    _SNAPSHOT_CACHE["key"] = None
    _SNAPSHOT_CACHE["value"] = None


def file_path():
    return private_path("assistant", ".rules.box", "OPS_ASSISTANT_CONFIG_DIR")


def box():
    key = salted_hmac("ops.assistant.rules.v1", file_path().name, secret=site_signing_key(), algorithm="sha256")
    return SecretBox(key.digest())


def documents(data):
    # Validate without stripping Markdown indentation or line endings.
    for key in DOCUMENTS:
        text_field(data, key, limit=8000, required=True)
    return {key: data[key] for key in DOCUMENTS}


def defaults():
    root = Path(__file__).with_name("assistant_prompts")
    try:
        return documents({key: (root / f"{key}.md").read_text(encoding="utf-8") for key in DOCUMENTS})
    except (OSError, ValueError, Problem) as exc:
        raise Problem(BROKEN, 503) from exc


def valid_actor(name):
    # Historical attribution must survive later changes to the account or its role.
    return isinstance(name, str) and 0 < len(name) <= 150 and name.isprintable() and not name.isspace()


def describe(history):
    latest = history[0] if history else {}
    is_default = latest.get("action") != "save"
    rules = defaults() if is_default else documents(latest)
    version = latest.get("version", "")
    # A reset follows the shipped defaults after upgrades. Keep the original
    # snapshot in history and invalidate stale editors if those defaults change.
    if is_default and any(latest.get(key) != rules[key] for key in DOCUMENTS):
        version = hashlib.sha256(version.encode() + json.dumps(rules, ensure_ascii=False).encode()).hexdigest()
    return {**rules, "version": version, "is_default": is_default, "history": history}


def _default_signature():
    root = Path(__file__).with_name("assistant_prompts")
    sig = []
    for key in DOCUMENTS:
        p = root / f"{key}.md"
        try:
            st = p.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def snapshot():
    path = file_path()
    try:
        require(not path.parent.is_symlink() and not path.is_symlink(), BROKEN, 503)
        st = path.stat()
        file_sig = (str(path), st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return describe([])
    except OSError as exc:
        raise Problem(BROKEN, 503) from exc

    # Include site signing key fingerprint + packaged defaults signature so tests/key rotations never serve stale cache.
    try:
        key_fp = hashlib.sha256(site_signing_key().encode("utf-8")).hexdigest()[:16]
    except (OSError, ValueError) as exc:
        raise Problem(BROKEN, 503) from exc
    cache_key = (file_sig, key_fp, _default_signature())
    if _SNAPSHOT_CACHE["key"] == cache_key and _SNAPSHOT_CACHE["value"] is not None:
        cached = deepcopy(_SNAPSHOT_CACHE["value"])
        if cached.get("is_default"):
            return describe(cached["history"])
        return cached

    try:
        with path.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
    except FileNotFoundError:
        invalidate_cache()
        return describe([])
    except OSError as exc:
        raise Problem(BROKEN, 503) from exc

    try:
        require(len(raw) <= MAX_BYTES, BROKEN, 503)
        history = json.loads(box().decrypt(raw))
        require(isinstance(history, list) and 1 <= len(history) <= MAX_HISTORY, BROKEN, 503)
        for row in history:
            require(isinstance(row, dict) and set(row) == {"version", "changed_at", "actor", "action", *DOCUMENTS}
                    and row["action"] in ("reset", "save") and valid_actor(row["actor"])
                    and re.fullmatch(r"[a-f0-9]{32}", row["version"])
                    and timezone.is_aware(datetime.fromisoformat(row["changed_at"])), BROKEN, 503)
            documents(row)
        result = describe(history)
        _SNAPSHOT_CACHE["key"] = cache_key
        _SNAPSHOT_CACHE["value"] = deepcopy(result)
        return result
    except (CryptoError, OSError, ValueError, TypeError, RecursionError, Problem) as exc:
        invalidate_cache()
        raise Problem(BROKEN, 503) from exc


def combined(rules):
    return "\n\n".join(rules[key] for key in DOCUMENTS)


def instructions() -> str:
    return combined(snapshot())


def catalog():
    from . import assistant_knowledge as knowledge, assistant_planner as planner, assistant_tools as tools_mod

    return {
        "tools": [{"name": k, "label": v} for k, v in planner.TOOLS.items()],
        "canonical_tools": tools_mod.tool_catalog_summary(),
        "features": sorted(planner.FEATURES),
        "periods": [{"code": k, "label": v} for k, v in knowledge.PERIODS.items()],
        "statuses": [{"code": k, "label": v} for k, v in planner.STATUS.items()],
        "previous_tools": [
            {"code": code, "label": "无上轮工具" if not code else f"上轮：{planner.TOOLS.get(code, code)}"}
            for code in PREVIOUS_TOOLS
        ],
    }


def preview(request, data):
    from . import assistant_planner

    required = {"action", "version", "question", "previous_tool", *DOCUMENTS}
    optional = {"model_id"}
    require(required <= set(data) <= (required | optional), "请核对调试字段")
    question = text_field(data, "question", limit=500, required=True)
    require(data["previous_tool"] in PREVIOUS_TOOLS, "不支持的上轮工具")
    model_id = data.get("model_id", "")
    require(isinstance(model_id, str) and len(model_id) <= 64, "模型标识格式不正确")
    draft = documents(data)
    require(data["version"] == snapshot()["version"], CONFLICT, 409)
    if "model_id" in data:
        result = assistant_planner.preview(request, question, data["previous_tool"], combined(draft), model_id=model_id)
    else:
        result = assistant_planner.preview(request, question, data["previous_tool"], combined(draft))
    require_manager(request)
    require(data["version"] == snapshot()["version"], CONFLICT, 409)
    return result


@never_cache
@endpoint("GET POST")
def manage(request, data):
    require_manager(request)
    require(not request.GET, "不支持在网址中传入规则")
    if request.method == "GET":
        require(not data, "读取规则无需提交数据")
        current = snapshot()
        require_manager(request)
        return {**current, "catalog": catalog()}

    action = data.get("action")
    if action == "preview":
        return preview(request, data)
    require(action in ("save", "reset"), "未知的规则操作")
    expected = {"action", "version"} | (set(DOCUMENTS) if action == "save" else set())
    require(set(data) == expected, "请核对工具助手规则字段")
    rules = documents(data) if action == "save" else defaults()
    with transaction.atomic():
        lock_settings(request)
        require(valid_actor(request.user.username), "操作账号格式错误")
        current = snapshot()
        require(data["version"] == current["version"], CONFLICT, 409)
        entry = {**rules, "version": uuid4().hex, "changed_at": timezone.now().isoformat(),
                 "actor": request.user.username, "action": action}
        history = [entry, *current["history"][:MAX_HISTORY - 1]]
        updated = describe(history)
        try:
            raw = box().encrypt(json.dumps(history, ensure_ascii=False).encode())
        except (CryptoError, OSError, ValueError) as exc:
            raise Problem(NOT_WRITABLE, 503) from exc
        require(len(raw) <= MAX_BYTES, "工具助手规则超出存储限制")
        Audit.objects.create(
            actor=request.user.username, action="update", object_type="AssistantRules", object_id="assistant",
            before={"is_default": current["is_default"]},
            after={"operation": action, "is_default": action == "reset",
                   "changed": [key for key in DOCUMENTS if current[key] != rules[key]]},
        )
        write_private(file_path(), raw, NOT_WRITABLE)
        invalidate_cache()
        return {**updated, "catalog": catalog()}
