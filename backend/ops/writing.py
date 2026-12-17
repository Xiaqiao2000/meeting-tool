"""Structured, read-only model generation. Configuration lives apart from credentials."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from http.client import HTTPException
import json
import re
import time

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache

from . import assistant, assistant_settings, model_selection
from .assistant_failures import GatewayFailure, report_failure
from .http import (
    Problem, audit, boolean, choice, endpoint, require, text_field, version,
)
from .models import WritingPolicy
from .quarterly import SECTION_KEYS, verify_session
from .site_files import site_signing_key
from .system_status import record_status
from .writing_sources import ACTIONS, SCENES, STYLES, authorize, material, options
from .writing_templates import apply_response, build_slots, messages_for, parse_model_json

SCHEDULES = {
    "daily": ("每日个人简报", "08:30"), "weekly": ("每周五工作周报", "16:00"),
    "monthly": ("月末总结", "16:00"), "quarterly": ("季末总结", "16:00"), "yearly": ("年末总结", "16:00"),
    "before_meeting": ("会前材料", "08:00"), "after_meeting": ("会后纪要", "17:00"),
    "after_remediation": ("整改完成复盘", "17:00"),
}


def policy_data(policy):
    schedules = []
    for key, (label, default) in SCHEDULES.items():
        saved = policy.schedules.get(key, {})
        schedules.append({
            "key": key, "label": label,
            "enabled": bool(saved.get("enabled", False)),
            "time": saved.get("time", default),
        })
    return {
        "version": policy.version,
        "scenes": [{"key": key, "label": label, "enabled": key in policy.enabled_scenes}
                   for key, label in SCENES.items()],
        "schedules": schedules,
    }


def policy_snapshot():
    return WritingPolicy.objects.filter(pk=1).first() or WritingPolicy(pk=1, version=0)


@never_cache
@endpoint("GET POST")
def settings_view(request, data):
    assistant_settings.require_manager(request)
    require(not request.GET, "不支持查询参数")
    if request.method == "GET":
        current = policy_data(policy_snapshot())
        assistant_settings.require_manager(request)
        return current
    require(set(data) == {"version", "enabled_scenes", "schedules"}, "请提交完整的写作设置")
    return save_policy(request, data)


@transaction.atomic
def save_policy(request, data):
    # Serialize the initial insert too, when no policy row exists to lock yet.
    assistant_settings.lock_settings(request)
    policy = WritingPolicy.objects.select_for_update().filter(pk=1).first() or WritingPolicy(pk=1, version=0)
    version(policy, data)
    scenes = data["enabled_scenes"]
    require(isinstance(scenes, list) and all(isinstance(k, str) and k in SCENES for k in scenes)
            and len(set(scenes)) == len(scenes), "写作场景无效")
    schedules = {}
    require(isinstance(data["schedules"], list), "请核对计划列表")
    now_iso = timezone.now().isoformat()
    for item in data["schedules"]:
        require(isinstance(item, dict), "计划格式无效")
        key = choice(item, "key", "", tuple(SCHEDULES))
        at = text_field(item, "time", required=True)
        require(key not in schedules and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at), "请核对计划时间或重复项")
        enabled = boolean(item.get("enabled"), "enabled")
        prev = policy.schedules.get(key, {})
        entry = {"enabled": enabled, "time": at}
        if enabled:
            entry["enabled_since"] = prev.get("enabled_since") if prev.get("enabled") else now_iso
        schedules[key] = entry
    require(schedules.keys() == SCHEDULES.keys(), "计划列表不完整")
    policy.enabled_scenes, policy.schedules = sorted(scenes), schedules
    policy.version += 1
    policy.save()
    audit(request.user, "writing_settings", policy, after={"scenes": scenes, "schedules": schedules})
    return policy_data(policy)


def fingerprint(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def source_fingerprint(doc):
    # The writing style changes wording, not the underlying work records.
    return fingerprint({k: v for k, v in doc.items() if k not in ("style", "stale_during_generation")})


def seal(user, doc, source_hash):
    # Only the prose is editable. Scope, project, numeric data, sources and
    # generated suggestions must not be substituted by a different browser.
    meta = {k: v for k, v in doc.items() if k not in ("digest", "sections")}
    meta["sections"] = [(r["key"], r["label"]) for r in doc["sections"]]
    return source_hash + "." + salted_hmac("ops.writing.preview", f"{user.pk}:{source_hash}:{fingerprint(meta)}",
                                           secret=site_signing_key(), algorithm="sha256").hexdigest()


def _split_batches(slots, max_projects_per_batch=5):
    project_ids = list(dict.fromkeys(
        slot.project_id for slot in slots.values() if slot.project_id is not None
    ))
    if len(project_ids) <= 6:
        return [slots]
    batches = []
    for i in range(0, len(project_ids), max_projects_per_batch):
        chunk_pids = set(project_ids[i:i + max_projects_per_batch])
        chunk = {k: s for k, s in slots.items() if s.project_id in chunk_pids}
        if chunk:
            batches.append(chunk)
    other = {k: s for k, s in slots.items() if s.project_id is None}
    if other:
        batches.append(other)
    return batches or [slots]


def _model_config_changed(config):
    return "revision" in config and config["revision"] != assistant_settings.snapshot()[1]


def _invoke_batches(config, doc, slots, action_label, style_label, text, custom_instruction):
    batches = _split_batches(slots)
    if len(batches) == 1:
        messages = messages_for(doc, slots, action_label, style_label, text, custom_instruction)
        if _model_config_changed(config):
            raise GatewayFailure("changed")
        return assistant._chat_completion(config, messages)

    def run_one(batch):
        messages = messages_for(doc, batch, action_label, style_label, text, custom_instruction)
        last_exc = None
        for attempt in range(2):
            # Queued batches and retries must recheck the file-backed registry outside the retry handler.
            if _model_config_changed(config):
                raise GatewayFailure("changed")
            try:
                raw = assistant._chat_completion(config, messages)
                parsed = parse_model_json(raw)
                return parsed, None
            except (HTTPException, OSError, ValueError, TypeError, KeyError, RecursionError, Problem) as exc:
                last_exc = exc
                if attempt == 0:
                    continue
        return None, last_exc

    combined = {}
    suggestions = []
    first_error = None
    succeeded = 0
    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
        results = list(pool.map(run_one, batches))
    for batch, (parsed, exc) in zip(batches, results):
        if parsed is not None:
            succeeded += 1
            advice = parsed.pop("suggestions", [])
            if isinstance(advice, list):
                suggestions.extend(advice)
            for k in batch:
                combined[k] = parsed.get(k, "")
        else:
            if first_error is None:
                first_error = exc
            for k in batch:
                combined[k] = ""
    if succeeded == 0 and first_error is not None:
        raise first_error
    combined["suggestions"] = suggestions[:3]
    return combined


def generate_document(user, data, *, verify=None, model_id=None):
    opt = options(data)
    action = choice(data, "action", "generate", tuple(ACTIONS))
    section = choice(data, "section", "", ("", *SECTION_KEYS))
    text = text_field(data, "text", limit=50000)
    custom_instruction = opt.get("custom_instruction", "")
    require((action == "generate" or (section and text)) and (not text or section), "请选择改写段落及原文")
    groups = {}
    doc = material(user, opt, groups)
    source_hash = source_fingerprint(doc)
    policy = policy_snapshot()
    # Scheduled jobs use only the site policy. A manual choice applies to this request alone.
    config = None
    if opt["scene"] in policy.enabled_scenes and model_id != "local":
        config = (assistant.llm_config() if model_id is None else
                  assistant.llm_config(user, model_id, scene=opt["scene"], action=action))
    slots, limited = build_slots(doc, groups, section, text, action=action) if config and doc["citations"] else ({}, False)
    # Sign the outcome of this request separately from the source fingerprint.
    # A section rewrite is not evidence about how the rest of the draft was written.
    doc["generation"] = {
        "action": action, "section": section, "submitted": len(slots), "accepted": 0, "limited": limited,
    }
    if slots:
        if verify:
            verify()
        authorize(user, opt)
        model_selection.check_before_send(config, scene=opt["scene"], action=action)
        started = time.monotonic()
        failure = code = None
        try:
            raw = _invoke_batches(config, doc, slots, ACTIONS[action], STYLES[opt["style"]], text, custom_instruction)
            candidate = deepcopy(doc)
            candidate["generation"]["accepted"] = apply_response(candidate, raw, slots, groups)
        except (HTTPException, OSError, ValueError, TypeError, KeyError, RecursionError, Problem) as exc:
            failure = exc
            if isinstance(exc, Problem):
                code = "template"
            elif isinstance(exc, GatewayFailure) and exc.code == "changed":
                code = "changed"
        else:
            if policy_snapshot().version != policy.version or _model_config_changed(config):
                code = "changed"
            else:
                doc = candidate
                if doc["generation"]["accepted"] < len(slots):
                    code = "partial"
        doc["generation"].update(model_selection.identity(config))
        if failure or code:
            outcome = "已保留本段原文" if section else "已保留按记录整理结果"
            if code == "partial":
                outcome = f"已采用 {doc['generation']['accepted']}/{len(slots)} 段，其余保留站内记录"
            detail, _ = report_failure(
                config, started, scene=opt["scene"], action=action, scope=opt["scope"],
                section=section, template_version=doc["template_version"], outcome=outcome, exc=failure, code=code,
            )
            # Statistical warnings are part of Word and Markdown exports. Keep diagnostics separate.
            doc["generation"]["failure_detail"] = detail
            if code != "changed":
                record_status("writing", error=detail, counts={"model_id": doc["generation"]["model_id"]})
        else:
            record_status("writing", counts={"model_id": doc["generation"]["model_id"]})
    elif model_id == "local":
        doc["warnings"].append("本次按站内记录整理，未调用模型。")
    elif doc.get("confirmed_actions") == []:
        doc["warnings"].append("暂无已记录的结论或关联行动项，未调用模型。")
    elif not doc["citations"] or config:
        if not any("模板容量" in warning for warning in doc["warnings"]):
            doc["warnings"].append("所选内容暂无可核实的材料，未调用模型。")
    else:
        doc["warnings"].append("当前场景或模型未启用，已按站内记录整理。")
    if section and text and doc["mode"] == "local":
        next(s for s in doc["sections"] if s["key"] == section)["text"] = text
    if verify:
        verify()
    authorize(user, opt)
    if slots and source_fingerprint(material(user, opt)) != source_hash:
        # Soften concurrent data updates during slow LLM calls: retain the generated prose and notify clearly.
        doc["stale_during_generation"] = True
        doc["warnings"].append("生成期间部分工作记录有更新，已保留当前生成结果，您可核对后保存或重新生成。")
    doc["digest"] = seal(user, doc, source_hash)
    return doc


@never_cache
@endpoint("POST")
def generate(request, data):
    require(not request.GET, "请使用请求体")
    model_id = data.pop("model_id", "")
    require(isinstance(model_id, str) and len(model_id) <= 64, "模型标识格式不正确")
    doc = generate_document(request.user, data, verify=lambda: verify_session(request), model_id=model_id)
    verify_session(request)
    return doc
