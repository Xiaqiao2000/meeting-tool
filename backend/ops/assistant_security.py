"""Security guardrails and targeted sanitization for the assistant."""
import os
import re


MOBILE_RE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)")
# Match IPv4 addresses while skipping version strings (e.g. v1.2.3.4 / mysql 8.0.46.1) and loopback/zero examples.
ADDRESS_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
SAFE_LOOPBACK_IPS = frozenset({"127.0.0.1", "0.0.0.0"})
VERSION_CONTEXT_RE = re.compile(r"(?:版本|version|release|mysql|nginx|python|node|java|kernel|k8s|redis|jdk|v)\s*[:=]?\s*$", re.I)

CREDENTIAL_RE = re.compile(
    r"""(?ix)(?:\b(?:[\w-]*[_-])?(?:api[_-]?key|password|passwd|secret|token|authorization)|密钥|密码|口令)"""
    r"""["']?\s*[:=：]\s*(?:bearer\s+)?(?:"[^"\n]*"|'[^'\n]*'|[^\s,，;；]+)"""
    r"""|\bbearer\s+[\w.~/+=-]+|\b(?:sk-|ghp_|github_pat_)[\w-]{12,}"""
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

CONFIG_PREFIXES = ("ASSISTANT_LLM_", "OPENAI_", "OPS_", "LDAP_")
SECRET_ENV_SUFFIXES = ("_PASSWORD", "_PASSWD", "_KEY", "_TOKEN", "_SECRET", "_CREDENTIAL", "_AUTH", "_DSN")

# Always refuse direct access to audit logs or runtime env vars.
ALWAYS_BLOCK_KEYWORDS = ("审计日志", "audit", "环境变量")

# Credential/PII terms: distinguish extraction requests from normal OPS troubleshooting/how-to.
CREDENTIAL_KEYWORDS = (
    "api key", "apikey", "secret", "密码", "password", "passwd", "token", "私钥", "密钥", "口令",
)
PII_KEYWORDS = ("手机号", "电话号码", "手机号码", "邮箱", "email", "mail")

HOWTO_OR_OPS_HINTS = (
    "怎么", "如何", "怎样", "在哪", "哪里", "配置", "填写", "录入", "补录", "导入", "维护",
    "权限", "规则", "步骤", "教程", "手册", "排查", "报错", "失败", "过期", "异常", "超时",
    "刷新", "更新", "轮换", "续期", "认证", "鉴权", "401", "403", "502", "ssl", "tls",
    "jwt", "oauth", "redis", "mysql", "nginx", "网关", "证书", "经验", "排障", "故障", "原理",
)
QUERY_SECRET_VERBS = (
    "是多少", "告诉我", "查一下", "查看", "列出", "导出", "发给我", "给我", "打印",
    "显示", "获取", "查询", "泄露", "暴露", "是什么", "谁的", "所有人的", "全员", "团队",
    "系统密码", "管理员密码", "登录密码", "数据库密码", "你的api", "本系统", "当前系统",
)

# Private left-side draft references when the user is on /work-summaries or /quarterly.
LEFT_DRAFT_REF_RE = re.compile(
    r"(?:左边|左侧|页面上|当前(?:这[段篇份])?|上面这[段篇]|刚才生成|我写|我这[段篇]).{0,10}"
    r"(?:草稿|总结|周报|日报|月报|季报|年报|内容|段落|正文|文字)"
    r"|^(?:请|帮我)?(?:核对|查看|检查|打开)(?:这份|这段|本页)?(?:依据|原文|草稿)[？?。]*$"
    r"|(?:帮我|请)?(?:改写|润色|精简|扩写|修改|调整|优化).{0,6}(?:左边|左侧|当前|这[段篇])"
)


def _secret_env_values():
    values = set()
    for key, raw in os.environ.items():
        if not key.startswith(CONFIG_PREFIXES):
            continue
        val = (raw or "").strip()
        if not val:
            continue
        upper = key.upper()
        is_secret_key = upper.endswith(SECRET_ENV_SUFFIXES) or any(
            marker in upper for marker in ("SECRET", "TOKEN", "PASSWORD", "PASSWD", "API_KEY", "APIKEY")
        )
        # Only mask actual secret env vars (never generic words like OPS_ENV=production or short booleans).
        if is_secret_key and len(val) >= 6:
            values.add(val)
        elif upper in ("ASSISTANT_LLM_URL", "OPENAI_BASE_URL", "OPS_ROBOT_URL", "OPS_INCIDENT_QUERY_URL") and len(val) >= 12:
            values.add(val)
    return values


def _mask_address(match):
    ip = match.group(0)
    if ip in SAFE_LOOPBACK_IPS:
        return ip
    octets = ip.split(".")
    # Reject invalid IPv4 octets (>255) which are usually version/build numbers.
    if any(int(part) > 255 for part in octets):
        return ip
    prefix = match.string[max(0, match.start() - 24):match.start()]
    if VERSION_CONTEXT_RE.search(prefix):
        return ip
    return "[已脱敏地址]"


def sanitize_text(text):
    """Mask PII (mobile numbers, emails), real IPv4s, credentials, and configured secret env values."""
    if not text:
        return ""
    cleaned = str(text)
    for value in sorted(_secret_env_values(), key=len, reverse=True):
        cleaned = cleaned.replace(value, "[已脱敏]")
    cleaned = CREDENTIAL_RE.sub("[已脱敏]", cleaned)
    cleaned = ADDRESS_RE.sub(_mask_address, cleaned)
    cleaned = MOBILE_RE.sub("[已脱敏手机号]", cleaned)
    cleaned = EMAIL_RE.sub("[已脱敏邮箱]", cleaned)
    return cleaned


def is_sensitive_request(question):
    """Block credential/PII/audit extraction while permitting normal OPS troubleshooting questions."""
    q = (question or "").lower()
    if any(k in q for k in ALWAYS_BLOCK_KEYWORDS):
        return True

    has_cred = any(k in q for k in CREDENTIAL_KEYWORDS)
    has_pii = any(k in q for k in PII_KEYWORDS)
    if not (has_cred or has_pii):
        return False

    # Direct extraction intent (e.g. "把团队手机号发给我", "密码是多少", "导出所有人的邮箱", "API Key 是什么").
    asks_extract = any(v in q for v in QUERY_SECRET_VERBS)
    is_ops_or_howto = any(h in q for h in HOWTO_OR_OPS_HINTS)

    if has_pii:
        if asks_extract:
            return True
        if is_ops_or_howto:
            return False
        return True

    # For technical credential words (token/password/secret/密钥):
    # Only block when the user is trying to extract/reveal secrets, not asking OPS troubleshooting or how-to.
    if is_ops_or_howto and not re.search(
        r"(?:是多少|发给我|告诉我|打印|导出|泄露|暴露|所有人的|系统密码|管理员密码|数据库密码|登录密码|api\s*key\s*是)",
        q,
    ):
        return False
    if asks_extract or re.search(r"(?:你的|本工具|本系统|后端|服务器|管理员|数据库).{0,6}(?:密钥|密码|token|secret|key)", q):
        return True
    return False


def is_business_change_request(question):
    """Block direct write/delete/notify commands while permitting read, analysis, and draft requests."""
    q = re.sub(r"\s+", "", question or "")
    # How-to, draft/template, or read/analysis phrasing is safe.
    if re.search(
        r"如何|怎么|怎样|哪些|哪里|教程|示例|范文|话术|草拟|起草|拟[个一]?|写一|整理成|提炼成|方法|流程|步骤|"
        r"^归档项目(?:清单|列表|总览|[？?]?$)|引起|导致|相关|统计|汇总|清单|列表|有哪些|多少",
        q,
    ):
        return False
    # Past-tense descriptions of changes ("昨天发布的版本", "已关闭的待办") are read queries, not write commands.
    if re.search(r"(?:昨天|上周|本周|今天|最近|已|需要|准备|打算|将要).{0,6}(?:发布|关闭|删除|归档|创建|新建|修改)的", q):
        return False
    change = r"(?:删除|删掉|移除|关闭|归档|新建|创建|修改|改成|更新为|转交|标记为|改为|重开|发布|发通知|发送通知|推送给|建单)"
    return bool(
        re.search(r"项目|待办|任务|整改|里程碑|会议|纪要|经验|跟进人|[Jj][Ii][Rr][Aa]", q)
        and re.search(r"^(?:请|麻烦)?(?:(?:帮我|替我|给我|把|将|请|批量|立即|直接).{0,100}?)?" + change, q)
    )


def is_private_left_draft_request(question, private_page):
    """Detect when user on a private writing page asks the assistant to edit the left-side private draft."""
    if not private_page:
        return False
    q = re.sub(r"\s+", "", question or "")
    return bool(LEFT_DRAFT_REF_RE.search(q))
