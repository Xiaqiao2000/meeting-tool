"""Factual limits shared by the answer and draft templates."""
import re


# Blanket / high-risk completion claims that must never be invented on open/pending items.
BLANKET_COMPLETION = re.compile(
    r"全部(?:已)?(?:完成|解决|闭环|修复|恢复|清零)|均已(?:完成|解决|闭环|恢复|修复)"
    r"|已(?:经)?(?:闭环|办结|清零|正式上线|全部完成)|成功(?:上线|交付|发布)"
    r"|验收通过|通过验收|正式上线|无需跟进|不再阻塞"
)
COMPLETION = re.compile(
    r"已(?:经|全部|顺利|经全部)?(?:完成|交付|上线|通过|验收|解决|闭环|恢复|修复|落地|办结|关闭|清零)"
    r"|全部完成|均已|完成了|成功(?:交付|上线|发布|解决|恢复|修复)|验收通过|正式上线|无需跟进|不再阻塞"
)
FACT_COMPLETION_HINTS = re.compile(
    r"已完成|完成|交付|上线|验收|解决|闭环|恢复|修复|落地|办结|关闭|处理过程|done|100%"
)

# Actions the read-only assistant / writing layer must NEVER claim to have executed unless in facts.
FAKE_ACTION = re.compile(r"已发送|已推送|已创建工单|已建单|已删除|已归档|已通知相关人员")

# Commitments / future promises or explicit person assignments.
FUTURE_COMMITMENT = re.compile(r"预计|承诺|定于|保证|按时完成|计划于")
ASSIGNMENT_CLAIM = re.compile(
    r"(?:负责|跟进|责任)人[为是：:]\s*([^\s，。；、,.;\n]{1,14})"
    r"|由([^\s，。；、,.;\n]{1,14})(?:负责|跟进|执行|完成(?!的(?:回答|回复|答复|摘要)))"
    r"|([\u4e00-\u9fff]{2,4})负责(?:执行|跟进|处理|落实|实施|。)"
)

# Quantitative / qualitative outcome claims: allowed only when facts carry matching evidence.
OUTCOME_CLAIMS = (
    (re.compile(r"完成率"), re.compile(r"完成度|完成率|%|％|已完成")),
    (re.compile(r"提升了|提高了"), re.compile(r"提升|提高|优化|改善|加快|增长")),
    (re.compile(r"降低了|减少了|缩短了"), re.compile(r"降低|减少|下降|缩短|缓解|压缩")),
    (re.compile(r"节省了|节约了"), re.compile(r"节省|节约|省去|减少")),
    (re.compile(r"(?:不存在|没有|无)(?:任何)?(?:风险|阻塞|延期|逾期)"),
     re.compile(r"无风险|暂无风险|没有风险|无阻塞|暂无阻塞|0\s*项阻塞|0\s*项逾期|没有逾期|无逾期|未发现风险")),
)

# High-impact status claims paired with their acceptable evidence patterns in facts.
STATUS_CLAIMS = (
    (re.compile(r"延期|逾期|超期"), re.compile(r"延期|逾期|超期|overdue|过期")),
    (re.compile(r"已?上线|已?投产"), re.compile(r"上线|投产|发布")),
    (re.compile(r"验收通过|通过验收|已验收"), re.compile(r"验收")),
    (re.compile(r"(?:达成|达到|完成)(?:了)?[^，。；]{0,12}里程碑"), re.compile(r"里程碑|已完成|100%")),
    (re.compile(r"已恢复|恢复正常|恢复服务"), re.compile(r"恢复|已恢复|恢复正常")),
    (re.compile(r"已关闭|已闭环|已清零"), re.compile(r"关闭|闭环|清零|已解决|已完成")),
)

# Backwards-compatible alias kept for any caller/test importing COMMITMENT.
COMMITMENT = re.compile(
    r"预计|承诺|定于|保证|按时完成|计划于|(?:负责|跟进|责任)人[为是：:]"
    r"|由[^，。；\n]{1,14}(?:负责|跟进|执行|完成(?!的(?:回答|回复|答复|摘要)))"
    r"|[\u4e00-\u9fff]{2,5}负责(?:执行|跟进|处理|落实|实施|。)|完成率|提升了|降低了|节省了"
    r"|(?:不存在|没有|无)(?:任何)?(?:风险|阻塞|延期|逾期)|已发送|已推送|已创建工单"
)


def _grounded_assignments(body, facts):
    for match in ASSIGNMENT_CLAIM.finditer(body):
        actor = next((g for g in match.groups() if g), "").strip("「」\"' ")
        if not actor:
            return False
        # Generic self-confirmation wording like "由你确认" is allowed; inventing a person name is not.
        if actor in ("你", "您", "本人", "团队", "相关方", "跟进人", "负责人", "汇报人"):
            continue
        if actor not in facts:
            return False
    return True


def supported_claims(body, facts, *, pending=False):
    facts_text = facts or ""
    # 1. Never allow fabricated side-effect actions not present in source facts.
    for match in FAKE_ACTION.finditer(body):
        if match.group(0) not in facts_text:
            return False

    # 2. Block ungrounded future promises / commitments unless explicitly present in facts.
    for match in FUTURE_COMMITMENT.finditer(body):
        if match.group(0) not in facts_text:
            return False

    # 3. Allow person assignments only when the named actor exists in facts.
    if not _grounded_assignments(body, facts_text):
        return False

    # 4. Allow outcome / metric claims when facts contain supporting evidence.
    for claim_re, evidence_re in OUTCOME_CLAIMS:
        if claim_re.search(body) and not evidence_re.search(facts_text):
            return False

    # 5. Guard completion claims: strict on purely pending items unless literally grounded in facts.
    if pending:
        if BLANKET_COMPLETION.search(body) and not BLANKET_COMPLETION.search(facts_text):
            return False
        for match in COMPLETION.finditer(body):
            if match.group(0) not in facts_text:
                return False
    else:
        if BLANKET_COMPLETION.search(body) and not BLANKET_COMPLETION.search(facts_text):
            if re.search(r"未完成|进行中|待处理|逾期|阻塞", facts_text):
                return False
        if COMPLETION.search(body) and not FACT_COMPLETION_HINTS.search(facts_text):
            return False

    # 6. High-impact status claims must have matching evidence in facts.
    return all(not claim_re.search(body) or evidence_re.search(facts_text)
               for claim_re, evidence_re in STATUS_CLAIMS)
