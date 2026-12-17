"""Encrypted, versioned OpenAI-compatible connections managed by SREs and the site admin."""

import copy
import hashlib
import json
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request
from uuid import uuid4

from django.core import signing
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from . import assistant_capabilities, login_encryption
from .assistant_failures import report_failure, safe_model_name
from .http import Problem, endpoint, manager, permit, require
from .models import Audit, Person
from .quarterly import verify_session
from .site_files import private_path, site_signing_key, write_private

CONFLICT = "配置已被其他窗口修改，请重新加载后再操作"
BROKEN = "无法读取已保存的模型配置，已暂停模型调用。请核对配置文件权限和站点密钥。"
EMPTY = {"mode": "deployment"}
NOT_WRITABLE = "无法保存模型配置，请核对服务账号的目录权限"
MAX_CONNECTIONS = 32
MAX_BYTES = 512 * 1024
LEGACY_FIELDS = {"action", "version", "base_url", "model", "api_key", "timeout"}
CONNECTION_FIELDS = LEGACY_FIELDS | {"model_id", "label", "description", "enabled"}
OPTIONAL_CONNECTION_FIELDS = {"reasoning", "tool_mode"}
DETECTION_TTL = 30 * 60
DETECTION_INVALID = "检测结果已过期或与当前连接不匹配，请重新检测或清除检测结果后再保存"
CONNECTION_KEYS = {"id", "label", "description", "base_url", "model", "timeout", "enabled", "api_key"}
ITEM_ACTIONS = ("set_default", "enable_model", "disable_model", "remove")

# In-process read cache keyed by path -> (mtime_ns, size, key_fp, data, version)
_SNAPSHOT_CACHE = {}


def _key_fingerprint():
    return hashlib.sha256(site_signing_key().encode("utf-8")).digest()


def file_path():
    return private_path("assistant", ".box", "OPS_ASSISTANT_CONFIG_DIR")


def box():
    return SecretBox(salted_hmac("ops.assistant.settings.v1", file_path().name, secret=site_signing_key(), algorithm="sha256").digest())


def snapshot():
    path = file_path()
    cache_key = str(path)
    version = "unavailable"
    try:
        st = path.stat()
    except FileNotFoundError:
        _SNAPSHOT_CACHE.pop(cache_key, None)
        return EMPTY, "deployment"
    except OSError:
        _SNAPSHOT_CACHE.pop(cache_key, None)
        return {"mode": "offline", "warning": BROKEN}, version
    try:
        key_fp = _key_fingerprint()
    except (OSError, ValueError):
        _SNAPSHOT_CACHE.pop(cache_key, None)
        return {"mode": "offline", "warning": BROKEN}, version
    cached = _SNAPSHOT_CACHE.get(cache_key)
    if cached and cached[:3] == (st.st_mtime_ns, st.st_size, key_fp):
        return copy.deepcopy(cached[3]), cached[4]
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        version = hashlib.sha256(raw).hexdigest()
    except FileNotFoundError:
        _SNAPSHOT_CACHE.pop(cache_key, None)
        return EMPTY, "deployment"
    except OSError:
        _SNAPSHOT_CACHE.pop(cache_key, None)
        return {"mode": "offline", "warning": BROKEN}, version
    try:
        data = json.loads(box().decrypt(raw))
        if (data.get("mode") not in ("custom", "offline", "deployment")
                or data.get("resume_mode", "deployment") not in ("custom", "deployment")):
            raise ValueError("invalid mode")
        # In-memory upgrade only. Keep the same connection ID until the gateway or model changes.
        if "models" not in data and data.get("base_url") and data.get("api_key"):
            record = {k: data[k] for k in ("base_url", "api_key", "model", "timeout")}
            record.update(id=version[:32], label=default_label(record), description="", enabled=True, reasoning=False)
            data = {"mode": data["mode"], "models": [record], "default_id": record["id"],
                    "changed_at": data.get("changed_at")}
        rows = data.get("models", [])
        if ((data["mode"] == "custom" and "models" not in data)
                or not isinstance(rows, list) or len(rows) > MAX_CONNECTIONS):
            raise ValueError("invalid registry")
        if any(not CONNECTION_KEYS <= item.keys() or not re.fullmatch(r"[a-f0-9]{32}", item["id"])
               or not item["api_key"] or not item["base_url"] or not item["label"]
               or type(item["enabled"]) is not bool
               or ("reasoning" in item and type(item["reasoning"]) is not bool)
               or item.get("tool_mode", "auto") not in assistant_capabilities.TOOL_MODES
               or (item.get("capabilities") is not None
                   and not assistant_capabilities.valid_capabilities(item["capabilities"])) for item in rows):
            raise ValueError("invalid connection")
        enabled = {item["id"] for item in rows if item["enabled"]}
        if len({item["id"] for item in rows}) != len(rows) or data.get("default_id", "") not in (enabled or {""}):
            raise ValueError("invalid default")
        _SNAPSHOT_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, key_fp, copy.deepcopy(data), version)
        return data, version
    except (CryptoError, OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        _SNAPSHOT_CACHE.pop(cache_key, None)
        # Never silently fall back to a live deployment gateway after a read failure.
        return {"mode": "offline", "warning": BROKEN}, version


def persist(data):
    path = file_path()
    content = box().encrypt(json.dumps(data, ensure_ascii=False).encode())
    require(len(content) <= MAX_BYTES, "模型配置过大，请减少接入项")
    write_private(path, content, NOT_WRITABLE)
    _SNAPSHOT_CACHE.pop(str(path), None)
    return hashlib.sha256(content).hexdigest()


def default_label(row):
    name = safe_model_name(row)
    return "自动识别" if name == "已隐藏" else name[:64]


def describe(data, version):
    from .assistant import deployment_config
    from .model_selection import preference_counts

    deployment = bool(deployment_config())
    mode = data["mode"]
    rows = data.get("models", [])
    default_id = data.get("default_id", "")
    selected = next((r for r in rows if r["id"] == default_id), {})
    try:
        pref_counts = preference_counts()
    except Exception:
        pref_counts = {}
    return {
        "mode": mode, "version": version, "deployment_enabled": deployment,
        "enabled": (mode == "custom" and bool(default_id)) or (mode == "deployment" and deployment),
        "default_id": default_id,
        "models": [{**{k: row[k] for k in CONNECTION_KEYS - {"api_key"}},
                    "reasoning": bool(row.get("reasoning", False)),
                    "tool_mode": row.get("tool_mode", "auto"), "capabilities": row.get("capabilities"),
                    "has_saved_key": bool(row["api_key"])}
                   for row in rows],
        "preference_counts": {row["id"]: pref_counts.get(row["id"], 0) for row in rows},
        "base_url": selected.get("base_url", ""), "has_saved_key": bool(selected.get("api_key")),
        "model": selected.get("model", ""), "timeout": selected.get("timeout", 120),
        "warning": data.get("warning", ""),
    }


def as_config(data):
    from .assistant import _normalize_llm_urls

    chat_url, _ = _normalize_llm_urls(data["base_url"])
    return {"url": chat_url, "api_key": data["api_key"],
            "model": data["model"], "timeout": data["timeout"], "managed": True,
            "reasoning": bool(data.get("reasoning", False)),
            "tool_mode": data.get("tool_mode", "auto"), "capabilities": data.get("capabilities"),
            "model_id": data["id"], "model_label": data["label"]}


def connection_identity(row):
    return row["base_url"], row["model"], row["api_key"], row.get("reasoning", False)


def detection_signer(version, target, row):
    # New connections get a fresh ID on each request. Bind to the submitted target instead.
    # Only the capability booleans and date are serialized into the browser's token.
    scope = json.dumps([version, target, *connection_identity(row)])
    try:
        key = salted_hmac("ops.assistant.detection.v1", scope, secret=site_signing_key(), algorithm="sha256")
    except (OSError, ValueError):
        raise Problem(BROKEN, 503) from None
    return signing.TimestampSigner(key=key.hexdigest(), salt="ops.assistant.capabilities.v1", fallback_keys=[])


def checked_fields(payload, current):
    from .model_gateway import validate_address

    rows = current.get("models", [])
    keys = set(payload) - OPTIONAL_CONNECTION_FIELDS
    if payload["action"] == "save":
        keys.discard("detection_token")
    legacy = keys == LEGACY_FIELDS
    modern = keys == CONNECTION_FIELDS
    require(legacy or modern, "模型配置字段不完整")
    require(not legacy or len(rows) <= 1, "已接入多个模型，请刷新后选择具体接入项", 409)
    target = rows[0]["id"] if legacy and rows else payload.get("model_id", "")
    old = next((row for row in rows if row["id"] == target), {})
    require(target == "" or old, "该接入项已不存在，请刷新后重试", 409)
    require(old or len(rows) < MAX_CONNECTIONS, "最多可配置 32 个模型")
    url, model, key = (payload[k] for k in ("base_url", "model", "api_key"))
    require(all(isinstance(s, str) for s in (url, model, key)), "模型配置格式不正确")
    url = validate_address(url.strip())
    model = model.strip()
    require(len(model) <= 160 and model.isprintable(), "模型名称需为不超过 160 位的可显示字符")
    timeout = payload["timeout"]
    require(type(timeout) in (int, float) and 0.5 <= timeout <= 120, "超时时间应为 0.5 至 120 秒")
    if not key and old.get("api_key"):
        require(url == old.get("base_url"), "服务地址已变化，请重新填写新服务的 API Key")
        key = old["api_key"]
    require(key and len(key) <= 2048 and all(33 <= ord(c) <= 126 for c in key),
            "请填写有效的 API Key，不能包含空格或换行")
    label, description, enabled = payload.get("label", ""), payload.get("description", ""), payload.get("enabled", True)
    reasoning = payload.get("reasoning", old.get("reasoning", False))
    tool_mode = payload.get("tool_mode", old.get("tool_mode", "auto"))
    require(isinstance(label, str) and len(label) <= 64 and label.isprintable(), "模型显示名最多 64 个可显示字符")
    require(isinstance(description, str) and len(description) <= 240 and description.isprintable(), "模型用途最多 240 个可显示字符")
    require(type(enabled) is bool, "请指定模型是否开放")
    require(type(reasoning) is bool, "请指定是否为推理模型")
    require(tool_mode in assistant_capabilities.TOOL_MODES, "请选择自动、原生工具、兼容工具或纯文本模式")
    label = label.strip() or default_label({"model": model, "api_key": key, "managed": True})
    description = description.strip()
    for field in (label, description):
        require(not re.search(r"https?://|(?:^|\s)(?:sk-|bearer\s)", field, re.I),
                "模型显示名和用途会公开，请勿填写服务地址或密钥")
    for secret in (key, *(row["api_key"] for row in rows)):
        require(all(secret != field and (len(secret) < 8 or secret not in field)
                    for field in (url, model, label, description)), "请将密钥只填入 API Key 栏")
    require(not any(r["id"] != target and r["label"].casefold() == label.casefold() for r in rows),
            "模型显示名重复，请换一个名称")
    # Keep logical connection ID stable across URL/model upgrades so personal preferences stay intact.
    row = {"id": target if old else uuid4().hex, "base_url": url, "model": model, "timeout": timeout,
           "api_key": key, "label": label, "description": description, "enabled": enabled,
           "reasoning": reasoning, "tool_mode": tool_mode}
    token = payload.get("detection_token", "")
    require(isinstance(token, str) and len(token) <= 2048 and token.isascii(), DETECTION_INVALID)
    if token:
        signer = detection_signer(payload["version"], target, row)
        try:
            result = signer.unsign_object(token, max_age=DETECTION_TTL)
        except (signing.BadSignature, ValueError, RecursionError):
            raise Problem(DETECTION_INVALID) from None
        require(assistant_capabilities.valid_capabilities(result), DETECTION_INVALID)
        row["capabilities"] = result
    elif old and connection_identity(old) == connection_identity(row) and old.get("capabilities"):
        row["capabilities"] = old["capabilities"]
    return target, row


def scope(request):
    return "\x00assistant-settings:" + request.session.session_key


def require_manager(request):
    permit(request.user.is_active and manager(request.user))
    verify_session(request)


def lock_settings(request):
    # The encrypted registry is shared across web workers. Use the same stable database
    # row for all writers, even on installations without a dedicated admin account.
    Person.objects.select_for_update().order_by("pk").values_list("pk", flat=True).first()
    permit(Person.objects.select_for_update().filter(
        pk=request.user.pk, username=request.user.username, role=request.user.role, is_active=True
    ).exists())
    verify_session(request)


@never_cache
@endpoint("POST")
def challenge(request, data):
    require_manager(request)
    require(not request.GET and not data, "无需提供模型参数")
    return login_encryption.issue_challenge(request, scope(request))


def decrypt(request, envelope):
    require(set(envelope) == {"challenge", "client_key", "ciphertext"}, "请通过模型配置页面提交加密内容")
    ciphertext = envelope["ciphertext"]
    require(isinstance(ciphertext, str) and len(ciphertext) <= 16384, "配置内容过长或格式不正确")
    try:
        clear = login_encryption.open_message(request, scope(request), envelope["challenge"],
                                              envelope["client_key"], ciphertext)
        payload = json.loads(clear)
    except (Problem, ValueError, RecursionError) as exc:
        raise Problem("配置请求已失效，请重新提交") from exc
    require(isinstance(payload, dict), "配置格式不正确")
    return payload


def test_connection(request, candidate, version):
    from .assistant import _chat_completion

    started = time.monotonic()
    config = as_config(candidate)
    messages = [{"role": "user", "content": "只回复 OK"}]
    try:
        try:
            _chat_completion(config, messages, probe=True)
        except HTTPError as exc:
            # Some reasoning models reject max_tokens. Only the fixed test phrase
            # may be retried with the normal request, never project or chat data.
            if exc.code not in (400, 422):
                raise
            require_manager(request)
            require(snapshot()[1] == version, CONFLICT, 409)
            config["timeout"] -= time.monotonic() - started
            if config["timeout"] <= 0:
                raise TimeoutError from None
            _chat_completion(config, messages)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError) as exc:
        require_manager(request)
        error, _ = report_failure(config, started, scene="settings", action="test", outcome="未更改当前配置", exc=exc)
        raise Problem(error, 400) from None
    require_manager(request)
    return {"ok": True, "elapsed_ms": round((time.monotonic() - started) * 1000)}


def probe_models(request, payload, current):
    from .assistant import _normalize_llm_urls
    from .model_gateway import open_managed, validate_address

    require(set(payload) <= {"action", "version", "base_url", "api_key", "model_id", "timeout"}, "模型拉取字段不正确")
    raw_url = payload.get("base_url", "")
    key = payload.get("api_key", "")
    target = payload.get("model_id", "")
    require(isinstance(raw_url, str) and isinstance(key, str) and isinstance(target, str), "模型拉取参数格式不正确")
    url = validate_address(raw_url.strip())
    rows = current.get("models", [])
    old = next((row for row in rows if row["id"] == target), {}) if target else {}
    require(target == "" or old, "该接入项已不存在，请刷新后重试", 409)
    if not key and old.get("api_key"):
        require(url == old.get("base_url"), "服务地址已变化，请重新填写新服务的 API Key")
        key = old["api_key"]
    require(key and len(key) <= 2048 and all(33 <= ord(c) <= 126 for c in key),
            "请填写有效的 API Key，不能包含空格或换行")
    _, models_url = _normalize_llm_urls(url)
    require(bool(models_url), "当前服务地址无法推导 /models 列表接口，请手动填写模型 ID")
    started = time.monotonic()
    cfg = {"url": models_url, "api_key": key, "model": "", "managed": True, "timeout": 10.0}
    req = Request(models_url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "Connection": "close"}, method="GET")
    models = []
    try:
        with open_managed(req, 10.0) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError("models response too large")
        body = json.loads(raw.decode("utf-8-sig"))
        items = None
        if isinstance(body, dict):
            if isinstance(body.get("data"), list):
                items = body["data"]
            elif isinstance(body.get("models"), list):
                items = body["models"]
        elif isinstance(body, list):
            items = body
        if not isinstance(items, list):
            raise ValueError("no model list")
        seen = set()
        for item in items:
            mid = item if isinstance(item, str) else (
                item.get("id") or item.get("model") or item.get("name") if isinstance(item, dict) else ""
            )
            if not isinstance(mid, str):
                continue
            mid = mid.strip()
            if not mid or len(mid) > 160 or not mid.isprintable() or (len(key) >= 8 and key in mid):
                continue
            if mid not in seen:
                seen.add(mid)
                models.append(mid)
                if len(models) >= 100:
                    break
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError) as exc:
        require_manager(request)
        error, _ = report_failure(cfg, started, scene="settings", action="probe_models", outcome="未更改当前配置", exc=exc)
        raise Problem(error, 400) from None
    require_manager(request)
    return {"models": models, "elapsed_ms": round((time.monotonic() - started) * 1000)}


def apply_change(current, payload):
    action = payload["action"]
    rows = current.get("models", [])
    default = current.get("default_id", "")
    mode = current["mode"]
    if action in ("disable", "resume", "reset"):
        require(set(payload) == {"action", "version"}, "切换模式无需提交模型参数")
        if action == "reset":
            return dict(EMPTY), {}
        if action == "disable":
            return (dict(current) if mode == "offline" else {**current, "mode": "offline", "resume_mode": mode}), {}
        require(mode == "offline", "当前未暂停模型调用")
        new = dict(current)
        new["mode"] = new.pop("resume_mode", "custom" if rows else "deployment")
        return new, {}

    if action == "save":
        target, item = checked_fields(payload, current)
    else:
        require(set(payload) == {"action", "version", "model_id"}, "请指定要修改的模型")
        target = payload["model_id"]
        item = next((r for r in rows if r["id"] == target), None)
        require(item, "该接入项已不存在，请刷新后重试", 409)
        if action == "set_default":
            require(item["enabled"], "请先启用模型再设为默认")
            return {**current, "default_id": target}, {"model_id": target}
        item = {**item, "enabled": action == "enable_model"}

    previous = next((r for r in rows if r["id"] == target), {})
    others = [r for r in rows if r["id"] != target]
    if target == default and not item["enabled"]:
        require(not any(row["enabled"] for row in others), "请先把其他已启用模型设为全站默认")
        default = ""
    elif item["enabled"] and (target == default or not default):
        default = item["id"]
    if action == "remove":
        rows = others
    elif target:
        rows = [item if row["id"] == target else row for row in rows]
    else:
        rows = [*rows, item]

    # An explicit global pause stays in effect during maintenance. The legacy
    # single-model "save and enable" operation keeps its original semantics.
    legacy = set(payload) == LEGACY_FIELDS
    next_mode = "custom" if default or current.get("resume_mode", mode) != "deployment" else "deployment"
    updated = {"models": rows, "default_id": default, "mode": next_mode}
    if mode == "offline" and not legacy:
        updated.update(mode="offline", resume_mode=next_mode)
    changes = {"key_changed": previous.get("api_key") != item["api_key"]}
    if not legacy:
        changes.update(model_id=item["id"], enabled=item["enabled"])
        if previous and target != item["id"]:
            changes["previous_id"] = target
    return updated, changes


@never_cache
@endpoint("GET POST")
def manage(request, data):
    require_manager(request)
    require(not request.GET, "不支持在网址中传入配置")
    if request.method == "GET":
        require(not data, "读取配置无需提交数据")
        return describe(*snapshot())
    payload = decrypt(request, data)
    action = payload.get("action")
    require(action in ("test", "detect", "probe_models", "save", "disable", "resume", "reset", *ITEM_ACTIONS), "未知的配置操作")
    if action in ("test", "detect"):
        current, version = snapshot()
        require(payload.get("version") == version, CONFLICT, 409)
        require(not current.get("warning"), "原配置不可读，请先恢复部署配置")
        target, candidate = checked_fields(payload, current)
        if action == "detect":
            def verify():
                require_manager(request)
                require(snapshot()[1] == version, CONFLICT, 409)

            result = assistant_capabilities.detect(as_config(candidate), verify)
            result["detection_token"] = (
                detection_signer(version, target, candidate).sign_object(result["capabilities"]) if result["ok"] else ""
            )
        else:
            result = test_connection(request, candidate, version)
        require(snapshot()[1] == version, CONFLICT, 409)
        return result
    if action == "probe_models":
        current, version = snapshot()
        require(payload.get("version") == version, CONFLICT, 409)
        require(not current.get("warning"), "原配置不可读，请先恢复部署配置")
        result = probe_models(request, payload, current)
        require(snapshot()[1] == version, CONFLICT, 409)
        return result

    with transaction.atomic():
        lock_settings(request)
        current, version = snapshot()
        require(payload.get("version") == version, CONFLICT, 409)
        require(not current.get("warning") or action == "reset", "原配置不可读，请先恢复部署配置")
        new, changes = apply_change(current, payload)
        new["changed_at"] = timezone.now().isoformat()
        Audit.objects.create(
            actor=request.user.username, action="update", object_type="AssistantSettings", object_id="assistant",
            before={"mode": current["mode"]}, after={"mode": new["mode"], "operation": action, **changes},
        )
        return describe(new, persist(new))
