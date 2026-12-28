"""Resolve questions about finding app features before dispatching to open-ended chat."""
import re


# Match navigation separately from business searches ("有哪些逾期") and how-to manual questions.
LOCATION = re.compile(
    r"在哪|去哪|哪里|哪儿|哪找|哪看|哪点|哪个(?:菜单|入口|页面|模块|地方|位置|选项|里)|"
    r"入口|找不到|怎么(?:进|打开|找到|找|搜|点开)|到哪|从哪|咋(?:进|找)|点哪|啥地方|什么地方|哪边"
)
EXTERNAL = re.compile(r"知乎|小红书|牛客|贴吧|考研|求职|面经|留学|互联网|网上|外网|站外|全网|github|reddit|v2ex|csdn", re.I)
CORRECTION = re.compile(
    r"(?:(?:我说|我问|我指|指|说|问)(?:的)?(?:是)?|就|那|不是[,，]?)?(?:咱们|我们|这个|该)?(?:本)?"
    r"(?:站内|系统|软件|应用|平台|工具|这里|项目主线)(?:[上内里中的呢啊呀面哪儿个在找]|入口|怎么找)*"
)
FOLLOWUP = re.compile(r"(?:那|具体|所以|那要|到底|然后|我)?(?:怎么(?:找|进|打开|发|发布|看|搜|新建)|在哪|哪里|从哪进|点哪|入口在哪|怎么进去|哪个菜单|去哪找)(?:里|儿|个|呢|啊|呀|看|找|发|进|的)*")
KNOWLEDGE = re.compile(r"经验[贴帖]|经验库|知识库|项目经验|排障经验|经验分享|经验文章|经验文档|经验记录|踩坑记录|智能查找|智能查询|找经验|查经验|搜经验")
DETAIL = re.compile(r"(?:请|能不能)?(?:再详细点|详细说说|继续|展开讲讲|还有呢|具体呢|再说一遍)[？?。！!]*")
TOPICS = (
    ("项目留言板", r"留言板|交接资料|发(?:布)?经验|新建经验|写经验"),
    ("经验知识库", KNOWLEDGE),
    ("会议纪要", r"会议纪要|纪要|会议记录|会议纪录"),
    ("会议中心", r"周会|月会|例会|开会|建会|会议"),
    ("OPS 大屏", r"大屏|投屏|态势分析"),
    ("项目总结", r"项目总结|项目周报|项目汇报"),
    ("工作总结", r"工作总结|个人周报|日报|周报|月报|年报|述职"),
    ("项目时间线", r"时间线|时间轴"),
    ("归档管理", r"归档|回收站"),
    ("模型配置", r"模型配置|我的模型|默认模型|换模型|选模型|模型设置|模型管理|配模型|切换模型"),
    ("消息推送", r"消息推送|提醒设置|逾期提醒|提醒联系人|企微提醒|推送配置"),
    ("运行状态", r"运行状态|排查编号"),
    ("后台设置", r"后台设置|人员管理|人员权限|人员设置|项目分组"),
    ("待办列表", r"待办|任务列表|我的任务|待处理|待转jira|工作强度"),
    ("项目冲刺", r"冲刺|甘特|每日速过|拖拽编排"),
    ("项目管理", r"项目列表|项目管理|在办项目|所有项目|全部项目|新建项目"),
    ("登录与工作台", r"首页|工作台"),
)


def _topic(text):
    return next((name for name, pattern in TOPICS if re.search(pattern, text)), "")


def compact(text):
    return re.sub(r"[\s。！？，,!?~～]+", "", text.lower())


def previous_topic(history):
    # Reuse only a recent user topic. Never trust a model-supplied name, link or permission.
    for turn in reversed(history):
        if turn["role"] != "user":
            continue
        if turn.get("navigation"):
            return turn["navigation"]
        earlier = compact(turn["content"])
        if CORRECTION.fullmatch(earlier) or FOLLOWUP.fullmatch(earlier) or DETAIL.fullmatch(earlier):
            continue
        return _topic(earlier)
    return ""


def destination(question, history):
    text = compact(question)
    if EXTERNAL.search(text):
        return ""
    topic = _topic(text)
    if topic and (LOCATION.search(text) or
                  re.fullmatch(r"(?:我想|我要|帮我|请帮我|我想要)?(?:找|看|查|搜)(?:一下|一个|个|篇|一篇)?经验[贴帖]?", text)):
        return topic
    if topic or not (FOLLOWUP.fullmatch(text) or CORRECTION.fullmatch(text)):
        return ""
    topic = previous_topic(history)
    if topic == "经验知识库" and re.search(r"怎么(?:发|发布|新建)", text):
        return "项目留言板"
    return topic


def knowledge_search(question, history):
    """An explicit topic after asking where to look should open real search results."""
    if EXTERNAL.search(question) or LOCATION.search(question):
        return ""
    match = re.fullmatch(r"(?:那|再|请|帮我|我想|我要|麻烦|就|能不能)*(?:搜搜|找找|搜一下|找一下|找|搜|查查|查一下|查看|搜索|查找)"
                         r"(?:个|一个|篇|一篇|关于|有关|一下)*(.+?)", question.strip(" 。！？?"))
    if not match:
        return ""
    term = match[1]
    if term.endswith(("经验贴", "经验帖")):
        return term[:-3].strip().removesuffix("的").removesuffix("相关").strip()
    if not _topic(term) and previous_topic(history) == "经验知识库":
        return term.strip(" 「」")
    return ""


def directions(topic, *, project_id=None, meeting_id=None):
    """Only app-owned paths. Unknown project and meeting contexts start at their respective lists."""
    board = f"/projects/{project_id}?tab=board" if project_id else "/projects"
    projects = f"/projects/{project_id}" if project_id else "/projects"
    return {
        "经验知识库": ("/knowledge", "在左侧「项目」下打开「经验知识库」，输入关键词后点「检索」，再点「展开全文」查看经验帖。也可按项目、分类或标签筛选。"),
        "项目留言板": (board, "打开「项目管理」，进入对应项目的「项目留言板」。有发布权限时，点「新建经验」填写并核对后发布。"),
        "会议中心": ("/meetings", "打开左侧「会议中心」，按会议名称和日期找到对应会议。"),
        "会议纪要": (f"/meetings/{meeting_id}/minutes" if meeting_id else "/meetings",
                 "在「会议中心」找到已结束的会议，打开「会议纪要」查看执行版或 KM 版。"),
        "OPS 大屏": ("/screen", "打开左侧「会议」下的「OPS 大屏」，可以选择指定会议查看态势。"),
        "项目总结": (projects + ("?tab=summaries" if project_id else ""), "在「项目管理」进入具体项目，打开「项目总结」并选择周期。"),
        "工作总结": ("/work-summaries", "在左侧「工作」下打开「工作总结」，选择范围和周期，再生成或查看历史总结。"),
        "项目时间线": (projects + ("?tab=timeline" if project_id else ""), "在「项目管理」打开具体项目，点「时间线」查看历史记录。"),
        "归档管理": ("/archives", "打开左侧「项目」下的「归档管理」，查看已归档项目。"),
        "模型配置": ("/models", "打开顶栏「我的模型」，在「可用模型」中点「设为我的默认」。单次提问可以在工具助手底部切换模型。"),
        "消息推送": ("/push", "打开「管理」下的「消息推送」，查看推送规则和提醒联系人。"),
        "运行状态": ("/settings?tab=status", "进入「后台设置」的「运行状态」，点「刷新状态」核对最近结果。"),
        "后台设置": ("/settings", "进入「管理」下的「后台设置」，按需选择人员管理或项目分组。"),
        "待办列表": ("/todos", "在左侧「项目」下打开「待办列表」，可以按项目、经办人和状态筛选。"),
        "项目冲刺": ("/sprints", "在左侧「项目」下打开「项目冲刺」，可拖拉拽编排普通项目里程碑或事件子事件/短期长期整改，在每日速过清单与 4 色风险甘特图中集中跟进。"),
        "项目管理": ("/projects", "在左侧「项目」下打开「项目管理」，点项目名称进入详情。"),
        "登录与工作台": ("/workbench", "打开左侧「工作」下的「工作台」，查看待处理工作和会议。"),
    }[topic]
