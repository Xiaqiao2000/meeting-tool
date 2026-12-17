"""Per-account model choices. Only this module turns a public ID into a gateway."""
import hashlib
import json
import re
import time

from django.db import transaction
from django.utils.crypto import salted_hmac
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from . import assistant_settings as registry
from .assistant_failures import report_failure
from .http import Problem, manager, require
from .models import Person
from .quarterly import verify_session
from .site_files import site_signing_key, write_private

# In-process read cache keyed by path -> (mtime_ns, size, key_fp, value)
_PREF_CACHE = {}
_PREF_FILE_RE = re.compile(r"-user-(\d+)\.pref$")


def _key_fingerprint():
    return hashlib.sha256(site_signing_key().encode("utf-8")).digest()


def preference_path(user):
    path = registry.file_path()
    return path.with_name(f"{path.stem}-user-{user.pk}.pref")


def _preference_box(user):
    scope = f"{preference_path(user).name}:{user.username}"
    return SecretBox(salted_hmac("ops.assistant.preference.v1", scope,
                                 secret=site_signing_key(), algorithm="sha256").digest())


def preference(user):
    if user is None:
        return ""
    path = preference_path(user)
    cache_key = (str(path), user.username)
    try:
        st = path.stat()
        key_fp = _key_fingerprint()
    except FileNotFoundError:
        _PREF_CACHE.pop(cache_key, None)
        return ""
    except (OSError, ValueError):
        return None
    cached = _PREF_CACHE.get(cache_key)
    if cached and cached[:3] == (st.st_mtime_ns, st.st_size, key_fp):
        return cached[3]
    try:
        with path.open("rb") as f:
            content = f.read(128)
    except FileNotFoundError:
        _PREF_CACHE.pop(cache_key, None)
        return ""
    except OSError:
        return None
    try:
        selected = _preference_box(user).decrypt(content).decode("ascii")
        if selected in ("", "local") or re.fullmatch(r"[a-f0-9]{32}", selected):
            _PREF_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, key_fp, selected)
            return selected
    except (CryptoError, OSError, ValueError):
        pass
    # Unreadable preference is treated as unavailable; never cache a corrupt read permanently.
    _PREF_CACHE.pop(cache_key, None)
    return None


def preference_counts():
    """Count active users whose personal preference points to each model_id."""
    base = registry.file_path()
    folder = base.parent
    prefix = f"{base.stem}-user-"
    if not folder.is_dir():
        return {}
    pks = []
    try:
        for entry in folder.iterdir():
            name = entry.name
            if not name.startswith(prefix) or not name.endswith(".pref"):
                continue
            m = _PREF_FILE_RE.search(name)
            if m:
                pks.append(int(m.group(1)))
    except OSError:
        return {}
    if not pks:
        return {}
    counts = {}
    for person in Person.objects.filter(pk__in=pks, is_active=True).only("pk", "username"):
        pref = preference(person)
        if pref and pref != "local":
            counts[pref] = counts.get(pref, 0) + 1
    return counts


def _catalog():
    from .assistant import deployment_config

    state, revision = registry.snapshot()
    if state["mode"] == "deployment":
        cfg = deployment_config()
        if cfg:
            scope = json.dumps([cfg["url"], cfg["model"]])
            try:
                key = salted_hmac("ops.assistant.deployment.v1", scope, secret=site_signing_key(),
                                  algorithm="sha256").hexdigest()[:32]
            except (OSError, ValueError):
                return {}, ""
            label = registry.default_label(cfg) if cfg["model"] else "内网大模型增强"
            return {key: {**cfg, "model_id": key, "model_label": label, "revision": revision}}, key
    elif state["mode"] == "custom":
        return {
            row["id"]: {**registry.as_config(row), "revision": revision, "description": row["description"]}
            for row in state["models"] if row["enabled"]
        }, state.get("default_id", "")
    return {}, ""


def _unavailable(scene, action):
    message, _ = report_failure({"model": "不可用"}, time.monotonic(), scene=scene, action=action,
                                outcome="未发送模型请求", code="unavailable")
    raise Problem(message, 409)


def check_before_send(cfg, *, scene, action):
    # Local searches and template construction can take long enough for an
    # operator to close this connection. Never send the old snapshot then.
    if cfg.get("model_id") and cfg.get("revision") != registry.snapshot()[1]:
        message, _ = report_failure(cfg, time.monotonic(), scene=scene, action=action,
                                    outcome="未发送模型请求", code="changed")
        raise Problem(message, 409)


def resolve(user=None, model_id="", *, scene="assistant", action="ask"):
    """An explicit choice never silently switches. A stale personal default smoothly falls back to site default."""
    require(isinstance(model_id, str) and len(model_id) <= 64, "模型标识格式不正确")
    if model_id == "local":
        return None
    models, default_id = _catalog()
    if model_id:
        if model_id not in models:
            _unavailable(scene, action)
        return dict(models[model_id])
    personal = preference(user)
    if personal == "local":
        return None
    if not models:
        return None
    if personal and personal in models:
        return dict(models[personal])
    if personal == "":
        if default_id not in models:
            _unavailable(scene, action)
        return dict(models[default_id])
    # Personal preference is disabled/removed/unreadable -> smoothly fall back to site default.
    if default_id in models:
        return {**models[default_id], "fallback_from_unavailable": True}
    return None


def identity(cfg):
    label = cfg.get("model_label") or registry.default_label(cfg)
    if label in ("自动识别", "内网大模型增强") and cfg.get("resolved_model"):
        label = registry.default_label(cfg)
    data = {"model_id": cfg.get("model_id", ""), "model_label": label}
    if cfg.get("fallback_from_unavailable"):
        data["fallback_from_unavailable"] = True
    return data


def public_config(request, data):
    require(not request.GET, "不支持指定其他账号或在网址中提交模型选择")
    user = request.user
    if request.method == "POST":
        require(set(data) == {"model_id"} and isinstance(data["model_id"], str), "请只提交自己的模型选择")
        personal = data["model_id"]
        with transaction.atomic():
            registry.lock_settings(request)
            models, default_id = _catalog()
            if personal not in ("", "local") and personal not in models:
                _unavailable("settings", "preference")
            try:
                encrypted = _preference_box(user).encrypt(personal.encode("ascii"))
            except (OSError, ValueError):
                raise Problem("无法保存个人模型选择，请核对站点密钥", 503) from None
            path = preference_path(user)
            write_private(path, encrypted, "无法保存个人模型选择，请核对目录权限")
            _PREF_CACHE.pop((str(path), user.username), None)
    else:
        require(not data, "读取模型选择无需提交数据")
        models, default_id = _catalog()
        personal = preference(user)
    verify_session(request)
    unavailable = personal not in ("", "local") and personal not in models
    fallback_from_unavailable = bool(unavailable and default_id in models)
    selected = default_id if fallback_from_unavailable else ("" if unavailable else (personal or default_id))
    return {
        "models": [{"id": key, "label": cfg["model_label"], "description": cfg.get("description", ""),
                    "reasoning": bool(cfg.get("reasoning", False))}
                   for key, cfg in models.items()],
        "can_manage": manager(user), "llm_enabled": bool(models), "default_id": default_id,
        "personal_id": personal or "", "preference_unavailable": unavailable,
        "fallback_from_unavailable": fallback_from_unavailable,
        "model_id": selected,
        "model_label": models[selected]["model_label"] if selected in models else "本地离线知识引擎",
    }
