"""Safe, correlated diagnostics for model requests. Never log messages or exception text."""
import re
import socket
import ssl
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from uuid import uuid4

from .runtime_log import event, request_id


# Only these fixed messages, followed by a request reference, may reach the status page.
FAILURES = {
    "auth": ("认证", "AI 服务认证未通过", "请联系系统 SRE 核对服务密钥"),
    "forbidden": ("授权", "AI 服务拒绝访问", "请联系系统 SRE 核对账号与模型权限"),
    "not_found": ("请求", "找不到所选模型或服务接口", "请切换其他模型，或联系 SRE 核对服务地址与模型 ID"),
    "quota": ("请求", "AI 服务额度不足", "请联系 SRE 核对账户余额与可用额度"),
    "rate_limit": ("请求", "当前请求较频繁，并发数已达上限", "请稍后重试，持续限流请联系 SRE"),
    "overloaded": ("请求", "AI 服务暂时不可用", "请稍后重试或切换其他模型"),
    "upstream": ("请求", "AI 服务返回错误", "请稍后重试，持续异常请联系 SRE 核对服务状态"),
    "too_large": ("请求", "待处理材料过长，超出模型容量", "请缩小日期范围或减少材料后重试"),
    "parameters": ("请求", "所选模型不支持当前请求参数", "请切换模型，或联系 SRE 检查是否为推理模型"),
    "request": ("请求", "AI 服务未接受本次请求", "请稍后重试，或联系 SRE 核对模型名称与接口"),
    "timeout": ("请求", "AI 响应超时", "请稍后重试、切换更快的模型或缩小材料范围"),
    "dns": ("连接", "无法解析 AI 服务地址", "请联系 SRE 核对域名与网络"),
    "tls": ("连接", "AI 服务安全连接失败", "请联系 SRE 核对证书配置"),
    "connect": ("连接", "模型连接失败", "请稍后重试，或联系 SRE 核对网络与服务地址"),
    "destination": ("地址校验", "服务地址未通过安全校验，未发送请求", "请核对模型地址及域名解析结果"),
    "peer": ("地址校验", "连接目标未通过安全校验，未发送请求", "请核对网关解析与代理配置"),
    "default_route": ("请求", "该服务要求填写明确的模型 ID", "请联系 SRE 填写模型 ID 或核对默认路由"),
    "unsupported_tools": ("工具调用", "网关不支持当前工具参数", "请检测模型能力或切换到文本指令兼容模式"),
    "response_size": ("读取响应", "AI 返回内容过长，超出接收上限", "请缩小材料范围或切换模型后重试"),
    "empty_response": ("读取响应", "AI 服务返回了空内容", "请稍后重试，持续出现请联系 SRE"),
    "invalid_response": ("解析响应", "AI 返回的格式无法识别", "请稍后重试，或联系 SRE 核对接口地址"),
    "gateway_error": ("解析响应", "AI 服务返回了异常提示", "请稍后重试，持续出现请联系 SRE"),
    "no_choices": ("解析响应", "AI 服务未返回生成结果", "请稍后重试，或联系 SRE 核对服务兼容性"),
    "empty_content": ("解析响应", "AI 此次未生成有效正文", "请稍后重试或切换其他模型"),
    "reasoning_only": ("解析响应", "模型思考耗尽长度，未输出最终正文", "请重试、缩短输入或联系 SRE 调高输出上限"),
    "truncated": ("解析响应", "生成内容达到长度上限而被截断", "请缩小材料范围或联系 SRE 调高输出上限"),
    "refused": ("解析响应", "内容被模型安全策略拦截", "请调整表述后重试"),
    "incomplete": ("读取响应", "AI 响应中途断开，未完整接收", "请稍后重试"),
    "response": ("解析响应", "AI 未返回可用内容", "请稍后重试或切换其他模型"),
    "template": ("模板核验", "AI 生成结果未通过格式核对，已保留原始整理结果", "可直接参考原稿或重试"),
    "partial": ("模板核验", "部分段落已按原始记录保留", "可核对后手动微调或对单段重试"),
    "evidence": ("来源核对", "AI 回复未正确关联本轮查询结果", "请以站内记录为准"),
    "changed": ("核对配置", "生成期间模型配置已更新", "请确认当前模型后重试"),
    "unavailable": ("选择模型", "所选模型已停用或暂不可用", "请切换其他可用模型或跟随全站默认"),
}


class GatewayFailure(ValueError):
    """Carry only diagnostic codes and allowlisted metadata across the gateway boundary."""
    def __init__(self, code, status=None, finish=None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.finish = finish if finish in ("stop", "length", "content_filter", "tool_calls", "function_call") else None


def known_diagnostic(text):
    message, _, reference = text.rpartition("。排查编号 ")
    return bool(re.fullmatch(r"[a-f0-9]{32}", reference)) and any(
        message == f"{reason}，{hint}" for _, reason, hint in FAILURES.values()
    )


def _category(exc):
    if isinstance(exc, GatewayFailure):
        return exc.code
    if isinstance(exc, HTTPError):
        classified = getattr(exc, "gateway_code", None)
        if classified in FAILURES:
            return classified
        return {
            401: "auth", 402: "quota", 403: "forbidden", 404: "not_found", 408: "timeout",
            413: "too_large", 422: "parameters", 429: "rate_limit", 503: "overloaded", 504: "timeout",
        }.get(exc.code, "upstream" if exc.code >= 500 else "request")
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, TimeoutError):
        return "timeout"
    if isinstance(cause, socket.gaierror):
        return "dns"
    if isinstance(cause, ssl.SSLError):
        return "tls"
    if isinstance(exc, (OSError, HTTPException)):
        return "connect"
    return "response"


def safe_model_name(cfg):
    name = cfg.get("resolved_model") or cfg.get("model") or ""
    if not name:
        return "网关默认" if cfg.get("managed") else "自动识别"
    if (not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)?", name) or len(name) > 96
            or re.search(r"(?i)^(?:sk-|sk_|bearer)|\d{11}|(?:\d+\.){3}\d+", name)
            or (cfg.get("api_key") and cfg["api_key"] in name)):
        return "已隐藏"
    return name


def report_failure(cfg, started, *, scene, action, outcome, exc=None, code=None,
                   scope="", section="", template_version=""):
    if (not code and isinstance(exc, HTTPError) and exc.code in (400, 422)
            and not getattr(exc, "gateway_code", None) and cfg.get("managed") and not cfg.get("model")):
        code = "default_route"
    code = code or _category(exc)
    stage, reason, hint = FAILURES[code]
    ref = request_id.get() or uuid4().hex
    event(
        "web" if request_id.get() else "worker", "assistant.failure", "WARNING",
        request_id=ref, scene=scene, action=action, model=safe_model_name(cfg), stage=stage, code=code,
        **({"model_id": cfg["model_id"]} if re.fullmatch(r"[a-f0-9]{32}", cfg.get("model_id", "")) else {}),
        http_status=exc.code if isinstance(exc, HTTPError) else exc.status if isinstance(exc, GatewayFailure) else None,
        **({"finish_reason": exc.finish} if isinstance(exc, GatewayFailure) and exc.finish else {}),
        duration_ms=round((time.monotonic() - started) * 1000),
        reason=reason, next_step=hint, outcome=outcome,
        **({"scope": scope, "section": section, "template_version": template_version} if template_version else {}),
    )
    return f"{reason}，{hint}。排查编号 {ref}", ref
