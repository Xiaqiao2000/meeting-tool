"""Offline intent selection, signed conversation state and the rules preview entry point."""
import re

from django.core import signing

from . import assistant_navigation as nav, assistant_knowledge as knowledge

TOOLS = {
    "analyze": "依据刚才查到的站内原文分析、总结、对比或改写",
    "notes": "查找经验", "note": "经验原文与处理过程", "related": "相关遗留工作",
    "summary": "周会发言草稿", "todo_draft": "待办建议",
    "projects": "全站项目概况", "project": "单个项目进展", "risks": "需要关注的项目",
    "tasks": "团队任务与整改", "task": "指定待办详情", "mine": "我的任务和工作量", "events": "生产事件",
    "milestones": "里程碑", "meetings": "会议列表", "meeting": "会议议程和纪要",
    "stale": "长期未更新的项目", "load": "成员待办负荷", "repeated": "重复故障",
    "weekly": "本周工作汇报", "personal_summary": "个人工作总结素材", "search": "站内综合搜索", "guide": "功能入口", "chat": "普通对话",
}
FEATURES = {topic for topic, _ in nav.TOPICS}
SALT = "ops.assistant.focus.v2"
LEGACY_SALT = "ops.assistant.focus.v1"
REFER = re.compile(r"上面|之前|那个|那篇|刚才|前面|第一|上次|当时|这篇|这条|它的|该篇|这份|其中")
ORDINAL = re.compile(r"第\s*([一二两三四五六七八九十]|\d{1,3})\s*(?:个|篇|条|场|项|份)")
DETAIL = re.compile(r"怎么(?:处理|做的|解决|修好|恢复|排查)|如何(?:处理|解决)|原文|(?:讲|说|写)(?:了|的|的是)?(?:什么|啥)|"
                    r"具体做法|处理过程|打开看看|(?:这篇|那篇)(?:文章)?(?:内容|详情|能展开|具体)")
RELATED = re.compile(r"(?:还|现在|目前|有没有|有没).{0,9}(?:类似|同类|相关|遗留|未完|没完|没解决|没处理|整改)|关联(?:的)?(?:问题|事件|整改|待办)")
DRAFT = re.compile(r"拟(?:个|一[份个篇段条])?|草拟|起草|提炼成|整理|写成|转成|生成|写[个一]|准备|带到|做[个一]|会上说|汇报一下")
GLOBAL = re.compile(r"全站|全局|所有项目|全部项目|各个?项目|跨项目|不限项目")
CURRENT = re.compile(r"(?:这个|当前|本|该)项目|此项目")
TOPIC_QUERY = re.compile(r"待办|整改|任务|项目|里程碑|周会|会议|纪要|故障|事件|经验|帖子|贴子|知识库|留言板|工作量")
GENERIC = re.compile(r"^(?:你好|早上好|晚上好|hi|hello)[！!？?。，,\s]*$|聊聊天|聊聊吧|讲个故事|笑话|天气|写诗|一首|开场白|主持词|发言稿范文|"
                     r"代码|脚手架|教程|范文|示例|举例|解释一下|^什么是|怎么优化|如何优化", re.I)
REFINE_WORK = re.compile(r"^(?:那|再|还有|换成|只看|看看|仅看|只要|其中|剩下|有)*"
                         r"(?:上周|昨天|今天|本周|这周|本月|上月|哪些|还|的|逾期|超期|阻塞|未完[成]?|没[做]?完[成]?|已完成|临期|了|呢|吗)+$")
MEETING_CURRENT = re.compile(r"本场|这场|本次会议|这次会|当前会议|这个会议|当前这场")
STATUS = {"pending": "未完成", "overdue": "逾期", "blocked": "阻塞", "done": "已完成", "due_soon": "临期"}
PROJECT_DETAIL = re.compile(r"(?:那|它|这个|刚才|上面)*(?:谁负责|谁在跟|谁跟进|谁汇报|负责人|进展|进度|风险|情况)[呢吗]?")

ANALYSIS = re.compile(r"总结|概括|归纳|分析|提炼|对比|比较|区别|异同|差异|侧重|改写|精简|缩短|浓缩|"
                      r"简短|简洁|简明|短一?点|一句话|说人话|换个说法|通俗|大白话|提取要点|重点|展开说|补充一下")

ALLOWED_PLAN_KEYS = {"tool", "keyword", "period", "index", "feature", "status", "assignee", "steps"}


def binding(user, cfg=None, private=""):
    # Bind only to user identity + role so switching models or navigating pages keeps unified context.
    # Private drafts are never stored inside context_token; every lookup re-verifies live DB ACL.
    return [user.pk, user.role]


def remember(user, cfg, private, state):
    return signing.dumps({"bound": binding(user, cfg, private), "state": state}, salt=SALT, compress=True)


def resume(data, bound):
    """Keep no server-side conversation. A saved reference is a lookup hint, never a grant.

    Scans backwards across up to 6 assistant turns so an intervening greeting or plain chat
    turn (which carries no context_token) does not erase the active site context.
    Any present but invalid or cross-user context_token still immediately aborts recovery.
    """
    turns = data.get("history") or []
    checked = 0
    for turn in reversed(turns):
        if turn.get("role") != "assistant":
            continue
        checked += 1
        token = turn.get("context_token")
        if token is not None and token != "":
            if not isinstance(token, str) or len(token) > 8192:
                return {}
            for salt in (SALT, LEGACY_SALT):
                try:
                    claim = signing.loads(token, salt=salt, max_age=8 * 3600)
                except signing.BadSignature:
                    continue
                stored_bound = claim.get("bound")
                if stored_bound == bound or (isinstance(stored_bound, list) and stored_bound[:2] == bound):
                    return claim["state"]
            return {}
        if checked >= 6:
            break
    return {}


def ordinal(q):
    match = ORDINAL.search(q)
    if not match:
        return None
    number = match[1].replace("两", "二")
    return int(number) if number.isdecimal() else "〇一二三四五六七八九十".index(number)


def local_intent(question, state):
    """High-confidence intent remains usable without a configured model or as a fallback."""
    q = nav.compact(question)
    if nav.EXTERNAL.search(q):
        return ""
    prior_notes = "ids" in state
    if (state.get("projects") and ordinal(q) is not None and "个" in q
            and not re.search(r"会议|任务|经验|帖子|里程碑|待办|写|整理|汇报", q)):
        return "project"
    if (re.search(r"拟|起草|提炼成|整理成|写成|转成|生成|写[个一]|准备|建议|拟稿", q)
            and re.search(r"待办|行动项|任务建议", q) and not re.search(r"怎么|如何|操作|模板", q)):
        return "todo_draft"
    if DRAFT.search(q) and re.search(r"周会上|会上说|项目.{0,5}总结|汇报一下|发言|汇报口径|汇报稿", q) and not re.search(r"怎么|如何|模板", q):
        return "summary"
    if (state and ANALYSIS.search(q) and not (CURRENT.search(q) or MEETING_CURRENT.search(q)
            or GLOBAL.search(q) or re.search(r"最近|新增|知识库|我的|工作总结|项目总结|所有|重点关注|模板|入口", q))
            and (not TOPIC_QUERY.search(q) or REFER.search(q) or ordinal(q)
                 or re.search(r"这几|这些|这[两\d]|上述|以上|刚刚", q))):
        return "analyze"
    if (state.get("tasks") and not re.search(r"项目|会议|经验|[贴帖]子|全站|所有|全部|怎么(?:建|改|查|做|转)", q)
            and (ordinal(q) is not None or re.search(r"谁(?:在)?(?:负责|跟进|处理|做)|负责人|什么时候到期|哪天到期|"
                                                     r"什么原因|为什么|为啥|谁的|卡在哪|截止日期|(?:这|那)条的进度", q))):
        return "task"
    if (not re.search(r"怎么|如何|导出|修订|创建|设置|操作|模板|汇报材料", q)
            and not re.search(r"上周.{0,8}(?:会议|例会|周会).{0,10}(?:未完|没完|工作|任务|结论|跟进|执行)", q)):
        if state.get("meetings") and (re.search(r"第.+场|那场|议题|定了什么|结论呢|议程呢", q)
                                      or MEETING_CURRENT.search(q)):
            return "meeting"
        if re.search(r"会议|周会|例会|月会|日会|晨会", q) and re.search(r"结论|纪要|决议|讨论了|讲了|定了|议程", q):
            if not MEETING_CURRENT.search(q) and not re.fullmatch(r"(?:会议)?纪要", q):
                return "meeting"
        if (re.search(r"(?:开了|开过|安排了|还有|有)(?:哪些|什么|几个|几场|啥)会|(?:最近|近期|这周|本周|上周|今天|昨天|下周).{0,6}(?:会议|周会|例会)|会议列表", q)
                and not re.search(r"准备|材料|汇报|任务|经验|待办|流程|入口", q)):
            return "meetings"
    if prior_notes and (knowledge.NEXT.search(q) or knowledge.PREVIOUS.search(q)) and not re.search(r"会议|项目|任务|待办", q):
        return "notes"
    if prior_notes and RELATED.search(q) and not (GLOBAL.search(q) or re.search(r"项目|会议|经验|[贴帖]子|我的", q)):
        return "related"
    if ((ordinal(q) is not None and ("篇" in q or prior_notes and "条" in q))
            or prior_notes and (DETAIL.search(q) or nav.DETAIL.fullmatch(q)) and not re.search(r"项目|会议|我的", q)):
        return "note"
    if knowledge.NOTE_WORD.search(q) or (("经验" in q or "知识库" in q or "留言板" in q)
                                        and (knowledge.RECENT.search(q) or re.search(r"今天|昨天|本周|上周|本月|更新|新发", q))):
        if not re.search(r"(怎么|如何|怎样)(?:发布|发|新建|编辑|删除|写|添加|搜索|收藏)|入口|上传|权限|操作指南", q):
            return "notes"
    if prior_notes and not TOPIC_QUERY.search(q) and (
        REFER.search(q) or re.search(r"^(?:那|只看|换成|帮我搜|查下|查一下|上周|昨天|今天|本周|本月|上一页|下一页)", q)
    ) and not re.search(r"逾期|超期|阻塞|负责人|跟进人|进度|完成度|进展", q):
        return "notes"
    if REFINE_WORK.fullmatch(q) and state.get("tool") in ("project", "projects", "mine", "tasks", "events", "milestones", "meetings"):
        return "tasks" if state["tool"] == "project" else state["tool"]
    if "项目" in q and re.search(r"没动静|没进展|没有进展|停滞|好久没动", q):
        return "stale"
    if re.search(r"重点关注|需要关注|值得关注|有风险的项目|项目风险榜", q) and not CURRENT.search(q):
        return "risks"
    if not state and re.search(r"对比|比较|分别看|同时查", q):
        return ""
    if not re.search(r"教程|入口|步骤|提醒|设置|创建|转jira|批量|汇报材料|附件|模板|工作量", q):
        if (re.search(r"卡在哪|推进得|推进的|完成度|进度怎样|进度怎么样|进度如何|进展如何|进展怎么样|做到哪|做得怎么样", q)
                and not re.search(r"我的|任务|待办|如何查看|怎么查看|里程碑|怎么算|怎么计算|怎么设置", q)):
            return "projects" if GLOBAL.search(q) else "project"
        if state.get("project") and PROJECT_DETAIL.fullmatch(q):
            return "project"
        if re.search(r"如何|怎么", q):
            return ""
        if re.search(r"(?:最近|之前|这周|昨天|本周|本月|全站|今天).{0,8}(?:生产事件|故障|出过事)", q) and "重复" not in q:
            return "events"
        if (not re.search(r"我|本人|会议|周会|上周会|全站|全部|所有|提醒|风险|整改|附件|经验|状态|交接|方法", q)
                and re.search(r"待办|任务", q) and re.search(r"逾期|阻塞|超期|没做完|没完成|未完成|到期", q)):
            return "tasks"
        if (not re.search(r"我|本人|这个项目|本项目|当前项目|该项目|会议|周会|整改|里程碑|项目|全站|全部|所有", q)
                and re.search(r"逾期|超期|阻塞|待办|没做完|没完成|到期|未完成", q)):
            return "tasks"
    return ""


def use_existing(question, history, chat_history, state):
    """Keep deterministic permission gates, established reports, explicit navigation and chat history intact."""
    if nav.compact(question) in ("最近的会议有哪些", "最近会议有哪些", "会议列表"):
        return True
    if nav.destination(question, chat_history or history) and not re.search(r"卡在哪|阻塞在哪", question):
        return True
    if nav.EXTERNAL.search(question) or (GENERIC.search(question) and not (state and REFER.search(question))):
        return True
    if nav.DETAIL.fullmatch(question) and not state.get("ids"):
        return True
    if nav.knowledge_search(question, chat_history or history) and not state and not knowledge.RECENT.search(question):
        return True
    return False


def needs_interpretation(question):
    if re.search(r"设置|怎么|如何|教程|手册|配置|搜一下|搜索|查找|导出|导入|快速了解|这个项目|本场|这场|我的待办|我有哪些|我的逾期|知识库\s*标签|附件", question):
        return False
    return bool(re.search(r"谁|哪|多久|怎样|什么|有没|几[个篇场条项]|帮我|多少|最近|能不能|了吗|对比|比较|区别|同时|分别|呢[？?]?$", question))


def preview(request, question, previous_tool, instructions, *, model_id=""):
    """Evaluate the draft selector using the exact same loop selection/validation engine (dry-run)."""
    from . import assistant_loop

    return assistant_loop.preview_selection(request, question, previous_tool, instructions, model_id=model_id)
