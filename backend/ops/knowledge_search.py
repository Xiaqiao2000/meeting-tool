"""Local, filter-aware retrieval. Only visible source text is returned for highlighting."""
import re

from django.db.models import Case, Exists, OuterRef, Q, When

from .http import require
from .models import ProjectNoteAttachment, ProjectNoteMetadata
from .notes import LINK_FIELDS, available_links, visible_links

# Split question framing without breaking host names, ticket keys or error codes.
QUESTION = re.compile(
    r"帮我|请问|有没有|怎么(?:样|办)?|如何|为什么|什么|哪里|哪些|之前|以前|上次|当时|最近|曾经|遇到|出现|发生"
    r"|查一下|找一下|找找|查找|搜索|相关|关于|一下|处理(?:方法|步骤|过)?|解决(?:方案|过)?|排查|排障|经验|记录"
    r"|生产环境|线上环境|线上|环境|文档|手册|笔记|方法|步骤|原因|问题|故障|事件|工单|的时候|的是|是|的|了|吗|呢"
)
WORDS = re.compile(r"[a-zA-Z0-9]+(?:[-_./:][a-zA-Z0-9]+)*|[\u3400-\u9fff]+")
IDENT = re.compile(r"^[a-zA-Z]{2,12}-\d+$")
EQUIVALENTS = (
    ("超时", "timeout", "timed out"), ("回滚", "回退"), ("告警", "报警"),
    ("宕机", "停机"), ("磁盘", "硬盘"), ("死锁", "deadlock"), ("重启", "restart"),
    ("内存溢出", "oom", "内存不足"), ("502", "bad gateway"), ("504", "gateway timeout"),
    ("慢查询", "slow query"), ("积压", "堆积", "lag"), ("证书", "ssl", "tls"), ("扩容", "扩充"),
)
ALIASES = {word: group for group in EQUIVALENTS for word in group}
BOUNDARY = re.compile(
    "(" + "|".join(sorted(
        {*(word for word in ALIASES if not word.isascii()),
         "连接", "数据库", "证书", "过期", "失败", "异常", "服务", "发布", "容量", "空间", "不足", "内存", "配置", "误报", "优化"},
        key=len, reverse=True,
    )) + ")"
)


def concepts(query):
    require(len(query) <= 200, "搜索内容最多 200 个字符")
    words = WORDS.findall(QUESTION.sub(" ", query))
    parts = [part for word in words for part in BOUNDARY.split(word) if part]
    # Never silently drop constraints on long searches. Fall back to literal phrases.
    if len(parts) > 8:
        parts = words if len(words) <= 8 else [query]
    return list(dict.fromkeys(ALIASES.get(word.casefold(), (word,)) for word in (parts or [query])))


def link_matches(rows, terms):
    # Read only relation IDs in the already filtered scope. Resolve every link once, not once per query word.
    refs = list(ProjectNoteMetadata.objects.filter(note_id__in=rows.order_by().values("pk")).exclude(
        jira_keys=[], event_ids=[], remediation_ids=[],
    ).values("note_id", "note__project_id", *LINK_FIELDS))
    choices = available_links({ref["note__project_id"] for ref in refs}, refs)
    matched = {group: [] for group in terms}
    for ref in refs:
        allowed = choices[ref["note__project_id"]]
        visible = visible_links(ref, allowed)
        values = [*visible["jira_keys"], *(allowed[key][pk]["title"]
                   for key in ("event_ids", "remediation_ids") for pk in visible[key])]
        for group in terms:
            if any(term.casefold() in value.casefold() for value in values for term in group):
                matched[group].append(ref["note_id"])
    return matched


def _term_predicates(choices, linked_ids):
    title, tags, project, body, files = Q(), Q(), Q(), Q(), Q()
    for term in choices:
        title |= Q(title__icontains=term)
        tags |= Q(metadata__tags__icontains=term)
        project |= Q(project__name__icontains=term)
        body |= Q(content__icontains=term)
        files |= Q(filename__icontains=term)
    linked = Q(pk__in=linked_ids)
    attachment = Exists(ProjectNoteAttachment.objects.filter(files, note_id=OuterRef("pk")))
    return title, tags, project, body, linked, attachment


def ranked_notes(rows, terms, query):
    links = link_matches(rows, terms)
    base_rows = rows
    score = Case(When(title__icontains=query, then=20), default=0)
    per_term = []
    strict = base_rows
    for choices in terms:
        title, tags, project, body, linked, attachment = _term_predicates(choices, links[choices])
        combined = title | tags | project | body | linked | attachment
        term_score = Case(When(title, then=8), When(linked, then=7), When(tags, then=6),
                          When(project, then=4), When(body, then=2), When(attachment, then=1), default=0)
        per_term.append((choices, combined, term_score))
        strict = strict.filter(combined)
        score += term_score
    strict_ranked = strict.annotate(relevance=score).order_by("-relevance", "-pinned", "-updated_at", "-pk")
    # Precision first: if all terms match, return exact multi-concept hits.
    # For longer natural-language queries (>= 3 concepts) with zero strict hits, relax to
    # core-term + OR-weighted scoring (at least half the concepts must hit, and explicit IDs remain mandatory).
    if len(terms) < 3 or strict_ranked.exists():
        return strict_ranked

    relaxed = base_rows
    any_match = Q()
    hits = Case(When(pk__isnull=True, then=0), default=0)
    relaxed_score = Case(When(title__icontains=query, then=20), default=0)
    for choices, combined, term_score in per_term:
        any_match |= combined
        if any(IDENT.match(t) for t in choices):
            relaxed = relaxed.filter(combined)
        hits += Case(When(combined, then=1), default=0)
        relaxed_score += term_score
    min_hits = max(2, (len(terms) + 1) // 2)
    return (
        relaxed.filter(any_match)
        .annotate(matched_groups=hits, relevance=relaxed_score)
        .filter(matched_groups__gte=min_hits)
        .order_by("-matched_groups", "-relevance", "-pinned", "-updated_at", "-pk")
    )


def explain_match(item, terms):
    fields = {
        "标题": [item["title"]], "标签": item["tags"], "项目": [item["project_name"]],
        "Jira": item["jira_keys"], "正文": [item["content"]],
        "事件": [row["title"] for row in item["events"]],
        "整改": [row["title"] for row in item["remediations"]],
        "附件": [file["filename"] for file in item["attachments"]],
    }
    matches = {}
    for label, values in fields.items():
        for value in values:
            for group in terms:
                for term in group:
                    if term.casefold() in value.casefold():
                        matches.setdefault(label, []).append(term)
    content = item["content"]
    offsets = [content.casefold().find(term.casefold()) for term in matches.get("正文", [])]
    start = max(0, min(offsets, default=0) - 42)
    item.update(match_excerpt=content[start:start + 180], match_fields=list(matches),
                matched_terms=list(dict.fromkeys(t for group in matches.values() for t in group)))
