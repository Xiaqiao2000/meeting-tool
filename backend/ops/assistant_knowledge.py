"""Read visible project notes and their live links. No model-supplied IDs or URLs."""
from datetime import date, timedelta
from functools import partial
import re

from django.utils import timezone

from . import assistant_reports, assistant_workload
from .assistant import NOTE_CATEGORY_LABELS, _add_citation, _clip, _display_name, sanitize_text
from .http import local_date_bounds
from .knowledge_search import concepts, ranked_notes
from .models import ProjectEvent
from .notes import available_links, note_metadata, note_rows, visible_links
from .work_items import items_for

PAGE_SIZE = 5
PERIODS = {"recent": "近7天", "today": "今天", "yesterday": "昨天", "week": "本周", "last_week": "上周",
           "month": "本月", "last_month": "上月"}
RECENT = re.compile(r"最近|近期|这几天|前几天|近来|新发|新增|新帖|新贴|新文章|新经验|最新|新分享|刚发|刚写")
NOTE_WORD = re.compile(r"经验[帖贴]|知识[帖贴]|经验文章|经验分享|经验文档|排障手记|值班手记|新[贴帖]|[贴帖]子")
NEXT = re.compile(r"下一页|下[一几]批|还有哪些|再来几篇|再看几篇|剩下的|更多经验")
PREVIOUS = re.compile(r"上一页|上[一几]批")
REFINE = re.compile(r"^(?:那|只看|换成|再看|上周|本周|今天|昨天|上月|本月|近\d+天|哪个是|哪些是|其中|这几篇|里面)")
ANY_TIME = re.compile(r"所有时间|不限时间|全部时间|历史|以前|之前")


def is_refinement(question):
    return bool(REFINE.search(question) and not NOTE_WORD.search(question))


def note_link(note):
    return f"/projects/{note.project_id}?tab=board&noteId={note.pk}"


def cite_note(note, cite):
    cite(ctype="note", title=note.title, subtitle=f"{note.project.name} · 查看原文", route=note_link(note))


def normalize_days(question):
    q = re.sub(r"\s+", "", question)
    q = re.sub(r"(?:最近|近|过去|这|前)([一两二三四五六七八九十])天",
               lambda m: f"近{'〇一二三四五六七八九十'.index(m[1].replace('两', '二'))}天", q)
    return re.sub(r"(?:这|前)(\d+)天", r"近\1天", q)


def time_range(question, plan, previous):
    today = timezone.localdate()
    q = normalize_days(question)
    if NEXT.search(q) or PREVIOUS.search(q):
        return tuple(date.fromisoformat(s) for s in previous["dates"]) if previous.get("dates") else None
    window = assistant_workload.bounds(q, today)
    if window:
        return window
    if ANY_TIME.search(q):
        return None
    if RECENT.search(q):
        return today - timedelta(days=6), today
    if plan.get("period"):
        return assistant_workload.bounds(PERIODS[plan["period"]], today)
    if previous.get("dates"):
        return tuple(date.fromisoformat(s) for s in previous["dates"])
    return None


def search_term(question, project, plan):
    q = question.replace(project.name, "") if project else question
    quoted = re.search(r"[「《“](.{1,80}?)[」》”]", q)
    if quoted:
        return quoted[1]
    term = plan.get("keyword", "").strip()
    if term and term in q and not (NOTE_WORD.fullmatch(term) or RECENT.fullmatch(term) or
                                   re.fullmatch(r"经验|经验库|知识库|留言板|文章|分享|知识|帖子|个人|我的|置顶|收藏", term)):
        return term
    if "keyword" in plan and not (NOTE_WORD.search(q) or re.search(r"之前那个|上次那个|刚才那个|有关|关于", q)):
        return ""
    # Remove the framing, retaining domain terms even when the model is unavailable.
    q = re.sub(r"(?:最近|过去|近|这|前)\s*[0-9一二两三四五六七八九十几]+\s*(天|周)|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?", "", q)
    q = re.sub(r"帮我|给我|请问|有没有|有没|是否有|有哪些|有多少|没有|还有吗|看一下|找一下|查一下|搜一下|"
               r"这个项目|当前项目|本项目|该项目|(?:所有|全部|各个|各|跨)项目|全站|全局|刚才|之前|前面|那个|那篇|那条|上回|上次|"
               r"这周|本周|上周|今天|今日|昨天|昨日|本月|这个月|上个月|上月|一共|多少篇|几篇|几条|"
               r"整理一下|查找|搜索|找找|查查|看看|最近|近期|近来|最新|新增|更新过|更新|新发[表布]?|发布|发表|分享|发了|"
               r"相关的?问题|有人|留下过?|沉淀过?|总结一下|总结下|简单总结|分析一下|归纳一下|概括一下|"
               r"收藏|置顶|知识库|经验库|留言板|经验[帖贴]?|[贴帖]子?|文章|记录|笔记|关于|有关|相关|方面|内容|"
               r"我想|我要|仅看|只看|我发(?:布|表)?|我写|我的|大家|大伙儿|有没有|有什么|什么|哪些|倒序|按时间|列出来|列出|"
               r"前几天|这几天|换成|再看|不限时间|所有时间|历史|以前|哪个是|其中|里面", "", q)
    return q.strip(" ？?。！!，,刚有个些我要找搜查看的新吗呢了么啊呀条篇点下过和那请")[:100]


def note_list(user, question, plan, project, previous):
    page_delta = int(bool(NEXT.search(question))) - int(bool(PREVIOUS.search(question)))
    page = max(0, previous["page"] + page_delta) if page_delta and previous else 0
    if page_delta and previous.get("tool") == "notes":
        term, filters, updated = previous["term"], previous["filters"], previous["updated"]
    else:
        filters = {}
        updated = bool(re.search(r"更新|修改|编辑|改过", question)) and "新增" not in question
        if "收藏" in question:
            filters["favorite"] = True
        if "置顶" in question:
            filters["pinned"] = True
        if re.search(r"(我|本人)(?:自己|最近|今天|昨天|本周|这周)?(?:发|写|新增|分享|创建)|我的经验", question):
            filters["mine"] = True
        category = next((code for code, label in NOTE_CATEGORY_LABELS.items() if label in question), "")
        if category:
            filters["category"] = category
            question = question.replace(NOTE_CATEGORY_LABELS[category], "")
        term = search_term(question, project, plan)
        if previous and not term:
            term = previous.get("term", "")
            filters = {**previous.get("filters", {}), **filters}
            if not re.search(r"新增|发布|新发", question):
                updated |= previous.get("updated", False)
    try:
        window = time_range(question, plan, previous)
    except (ValueError, OverflowError):
        return clarification("没有识别出有效的起止日期。可以说“本周”或“近 7 天”。")
    rows = note_rows(user)
    field = "updated_at" if updated else "created_at"
    scope = [project.name if project else "全站"]
    if project:
        rows = rows.filter(project=project)
    if window:
        left, right = window
        start, end = local_date_bounds(left, right)
        rows = rows.filter(**{field + "__gte": start, field + "__lt": end})
        scope.append(str(left) if left == right else f"{left} 至 {right}")
    for key, label, condition in (
        ("mine", "我发布的", {"author": user}), ("favorite", "我的收藏", {"is_favorite": True}),
        ("pinned", "置顶", {"pinned": True}), ("category", NOTE_CATEGORY_LABELS.get(filters.get("category"), ""),
                                         {"category": filters.get("category")}),
    ):
        if filters.get(key):
            rows = rows.filter(**condition)
            scope.append(label)
    if term:
        rows = ranked_notes(rows, concepts(term), term)
        scope.append(f"“{term}”")
    if window or not term:
        rows = rows.order_by("-" + field, "-pk")
    total = rows.count()
    page = min(page, max(0, (total - 1) // PAGE_SIZE))
    offset = page * PAGE_SIZE
    notes = list(rows.prefetch_related(None)[offset:offset + PAGE_SIZE])
    verb = "更新" if updated else "新增" if window else "查到"
    scope_text = " · ".join(scope)
    info = f"{scope_text}，{verb} {total} 篇经验。"
    if not total:
        info = f"{scope_text}，没有符合条件的{verb if window else ''}经验。"
    elif total > len(notes):
        info += f"以下是第 {offset + 1} 至 {offset + len(notes)} 篇。"
    lines, citations, suggestions = [info], [], []
    cite = partial(_add_citation, citations, set(), user)
    for index, note in enumerate(notes, 1):
        instant = timezone.localtime(getattr(note, field))
        author = _display_name(note.author)
        lines.append(f"{index}. 《{_clip(note.title, 65)}》　{note.project.name} · {author} · {instant:%m-%d %H:%M}")
        cite(ctype="note", title=note.title, subtitle=f"{note.project.name} · {author} · {instant:%m-%d %H:%M}",
             route=note_link(note))
    cite(ctype="note", title="经验知识库", subtitle="查看经验和筛选条件",
         route="/knowledge" + (f"?project_id={project.pk}" if project else ""))
    if notes:
        suggestions.append("第一篇讲了什么？")
        suggestions.append("简单总结一下" if len(notes) == 1 else "对比一下这几篇")
    if total > offset + len(notes):
        suggestions.append("下一页")
    if page:
        suggestions.append("上一页")
    if not notes:
        suggestions.append("全站最近有哪些新增的经验帖？")
    note_entries = [
        {"id": n.pk, "title": _clip(n.title, 80), "project_id": n.project_id, "project_name": n.project.name}
        for n in notes
    ]
    note_ids = [n.pk for n in notes]
    state = {
        "tool": "notes",
        "ids": note_ids,
        "list_ids": note_ids,
        "note_list": note_entries,
        "selected_notes": [],
        "page": page,
        "term": term,
        "updated": updated,
        "dates": [str(day) for day in window] if window else [],
        "filters": filters,
        "project": project.pk if project else None,
    }
    list_meta = {
        "kind": "notes",
        "page": page + 1,
        "total": total,
        "has_prev": page > 0,
        "has_next": total > offset + len(notes),
    }
    return {"answer": "\n".join(lines), "citations": citations, "suggestions": suggestions,
            "scope": scope[0], "label": (verb if window else "查找") + "经验", "state": state,
            "list_meta": list_meta}


def clarification(text):
    return {"answer": text, "citations": [{"type": "note", "title": "经验知识库",
            "subtitle": "重新选择经验", "route": "/knowledge"}], "suggestions": ["最近有哪些新增的经验帖？"],
            "scope": "全站", "label": "确认经验", "state": {}}


def title_matches(user, ids, phrase):
    """Allow short titles such as 网关排障 for 网关超时排障手册 within the last visible page."""
    words = re.sub(r"^(?:我说的是|我指的是|重点看|只看|就看|展开讲讲|讲讲|关于)|(?:那一?篇|这篇|的呢|呢)$",
                   "", phrase.strip(" ？?！!。《》")).casefold()
    if not 2 <= len(words) <= 80:
        return []
    exact, matches = [], []
    for pk, title in note_rows(user).filter(pk__in=ids).values_list("pk", "title"):
        if title.casefold() == words:
            exact.append(pk)
            continue
        letters = iter(title.casefold())
        if all(ch in letters for ch in words):
            matches.append(pk)
    return [pk for pk in ids if pk in (exact or matches)]


def classify_linked_events(events, *, max_handled=5, max_background=3, counts=None):
    """Traverse ALL visible linked events before capping, strictly separating actual handling from causes/descriptions.

    NEVER labels event reason, affected_service, or manual description as actual executed handling.
    Returns (handled_entries, background_entries, referenced_events).
    """
    handled_entries = []
    background_entries = []
    referenced = []
    seen_ids = set()

    def mark(ev):
        if ev.pk not in seen_ids:
            seen_ids.add(ev.pk)
            referenced.append(ev)

    # Pass 1: traverse ALL events to find actual executed handling (incident.handle_process only).
    handled_count = 0
    for ev in events:
        if ev.incident_id and (ev.incident.handle_process or "").strip():
            handled_count += 1
            if len(handled_entries) < max_handled:
                handled_entries.append({
                    "event": ev,
                    "title": _clip(ev.title, 70),
                    "handle_process": _clip(ev.incident.handle_process, 800),
                })
                mark(ev)

    # Pass 2: collect non-handling context (cause / affected_service / manual description) separately.
    for ev in events:
        meta_bits = []
        if ev.incident_id:
            if (ev.incident.affected_service or "").strip():
                meta_bits.append("影响范围：" + _clip(ev.incident.affected_service, 200))
            if (ev.incident.reason or "").strip():
                meta_bits.append("事件原因：" + _clip(ev.incident.reason, 300))
        if (ev.description or "").strip():
            meta_bits.append(("事件描述：" if ev.incident_id else "手填事件描述：") + _clip(ev.description, 200))
        if meta_bits and len(background_entries) < max_background:
            background_entries.append({
                "event": ev,
                "title": _clip(ev.title, 70),
                "meta": "；".join(meta_bits),
            })
            mark(ev)

    if counts is not None:
        counts.update(handling_records=handled_count, displayed_handling=len(handled_entries))
    return handled_entries, background_entries, referenced


def reading(user, state, ids, *, include_related=True, cite_events=True, emphasis=None):
    """Fetch the articles in display order with strictly classified linked event facts.

    Preserves original note_list/list_ids separately from selected_notes so follow-up
    ordinals (e.g. summarize #2 then ask #1, or compare #1 and #2) always resolve accurately.
    """
    rows = note_rows(user).filter(pk__in=ids).prefetch_related(None)
    notes = {n.pk: n for n in rows}
    if not ids or any(pk not in notes for pk in ids):
        return clarification("找不到对应的经验，或其中有文章已不可见。请重新查询后再问。")
    citations, sources, excerpts = [], [], []
    cite = partial(_add_citation, citations, set(), user)
    per_note_budget = min(10000, 18000 // len(ids))
    orig_list_ids = list(state.get("list_ids") or state.get("ids") or ids)
    note_stats, project_rows = [], {}
    pending_refs = []
    for pk in ids:
        cite_note(notes[pk], cite)
    for pk in ids:
        note = notes[pk]
        body = sanitize_text(note.content).strip() or "没有可用正文。"
        title = f"《{_clip(note.title, 80)}》（项目：{sanitize_text(note.project.name)}）"
        sections = {"body": "【经验正文（一般建议与参考方法，非已执行处置）】\n" + _clip(body, per_note_budget)}
        excerpt_bits = [f"《{_clip(note.title, 80)}》　{_clip(body, 150)}"]
        if include_related:
            events, pending, _ = source_details(user, note, project_rows=project_rows)
            counts = {"linked_events": len(events), "pending_tasks": len(pending)}
            handled_entries, background_entries, referenced_events = classify_linked_events(events, counts=counts)
            if cite_events:
                for ev in referenced_events:
                    cite(ctype="event", title=ev.title, subtitle=f"{note.project.name} · 关联事件",
                         route=f"/projects/{note.project_id}?tab=events&event={ev.pk}")
            if handled_entries:
                h_lines = [f"- 事件「{h['title']}」实际处理过程：{h['handle_process']}" for h in handled_entries]
                sections["handling"] = "【关联事件实际处理过程（已执行处置）】\n" + "\n".join(h_lines)
                excerpt_bits.append("关联事件实际处理过程：" + "；".join(h.lstrip("- ") for h in h_lines[:2]))
            else:
                missing = "关联事件未填写处理过程" if events else "未查到可见的关联事件"
                sections["handling"] = f"【关联事件实际处理过程】{missing}。未查到实际处置记录，无法确认当时是否解决、如何解决。"
            if background_entries:
                b_lines = [f"- 事件「{b['title']}」：{b['meta']}" for b in background_entries]
                sections["background"] = "【关联事件原因与背景（非已执行处置）】\n" + "\n".join(b_lines)
            if pending or emphasis:
                pend_lines = [
                    f"- {_clip(r['title'], 80)}"
                    + (f"（截至 {r['end_date']}）" if r.get("end_date") else "")
                    for r in pending[:5]
                ]
                sections["pending"] = "\n".join([
                    f"【关联未完成工作】共 {len(pending)} 项。未完事项数量不能证明故障是否解决。", *pend_lines,
                ])
            if emphasis:
                # Focus affects order, never which evidence the model can see.
                number = orig_list_ids.index(pk) + 1
                note_stats.append({"ref_index": number, **counts})
                title = f"原列表第 {number} 篇 " + title
                first = "handling" if emphasis == "overview" else emphasis
                sections = {first: sections[first], **sections}
                excerpt_bits = [title, *(_clip(value, 320 if key == first else 180)
                                         for key, value in sections.items())]
                if emphasis == "pending":
                    for row in pending[:3]:
                        assistant_reports.task_link(cite, row)
                    if len(ids) == 1:
                        pending_refs = assistant_reports.task_refs(pending[:5])
        sources.append("\n".join([title, *sections.values()]))
        excerpts.append("\n".join(excerpt_bits))

    orig_note_list = list(state.get("note_list") or [])
    if not orig_note_list:
        orig_note_list = [
            {"id": pk, "title": _clip(notes[pk].title, 80), "project_id": notes[pk].project_id,
             "project_name": notes[pk].project.name}
            for pk in ids
        ]
    focus = {
        **state,
        "ids": list(ids),
        "list_ids": orig_list_ids,
        "note_list": orig_note_list,
        "selected_notes": list(ids),
    }
    if len(ids) == 1:
        focus.update(tool="related" if emphasis == "pending" else "note", project=notes[ids[0]].project_id)
    if emphasis == "pending" or (emphasis and state.get("tool") == "related"):
        focus["tasks"] = pending_refs
    return {"answer": "\n\n".join(excerpts), "_evidence": "\n\n".join(sources),
            **({"stats": {"matched_total": len(ids), "notes": note_stats}} if emphasis else {}),
            "citations": citations, "scope": f"所选 {len(ids)} 篇经验", "state": focus,
            "suggestions": ["当时是怎么解决的？", "现在还有关联工作吗？"] if len(ids) == 1
                           else ["第一篇讲了什么？", "对比这两篇"]}


def resolve_note(user, state, index):
    list_ids = state.get("list_ids", state.get("ids")) or []
    selected = state.get("selected_notes") or state.get("ids") or []
    ids = list_ids if index is not None else (selected or list_ids)
    if not ids or not set(ids).issubset(list_ids) or (index is not None and not 1 <= index <= len(ids)):
        return None, clarification("找不到对应的经验。请告诉我标题或关键词，我可以重新查找。")
    if index is None and len(ids) > 1:
        reply = clarification("你指的是刚才列表里的哪一篇？可以直接说“第二篇”，也可告诉我关键词。")
        reply["state"] = state
        reply["suggestions"] = [f"第{i}篇讲了什么？" for i in range(1, min(3, len(ids)) + 1)]
        return None, reply
    note = note_rows(user).prefetch_related(None).filter(pk=ids[(index or 1) - 1]).first()
    if not note:
        return None, clarification("这篇经验已不可见。可以换个关键词重新查找。")
    return note, None


def source_details(user, note, *, project_rows=None):
    """Separate a documented method, an incident's actual handling and still-open tasks."""
    metadata = note_metadata(note)
    allowed = available_links([note.project_id], [metadata])[note.project_id]
    links = visible_links(metadata, allowed)
    # Article reads need only linked tasks. Drafts also need the full project.
    if project_rows is not None and not any(links.values()):
        return [], [], []
    events = list(ProjectEvent.objects.filter(project=note.project, pk__in=links["event_ids"]).select_related("incident"))
    if project_rows is None:
        project_rows = {}
    if note.project_id not in project_rows:
        project_rows[note.project_id] = items_for(user, scope="all", archived=None, project_id=note.project_id)
    rows = project_rows[note.project_id]
    pending = [r for r in rows if r["status"] != "done" and (
        r["event_id"] in links["event_ids"] or
        (r["item_kind"] != "todo" and r["id"] in links["remediation_ids"]) or
        (r.get("jira_key") and r["jira_key"] in links["jira_keys"])
    )]
    return events, pending, rows


def detail(user, note, tool, *, state=None):
    events, pending, rows = source_details(user, note)
    title = f"《{note.title}》"
    handled_entries, background_entries, referenced_events = classify_linked_events(events)
    linked = [f"「{h['title']}」的处理过程是{h['handle_process']}" for h in handled_entries]
    citations = []
    cite = partial(_add_citation, citations, set(), user)
    cite_note(note, cite)
    for event in referenced_events:
        cite(ctype="event", title=event.title, subtitle=f"{note.project.name} · 关联事件",
             route=f"/projects/{note.project_id}?tab=events&event={event.pk}")
    if tool == "related":
        lines = [f"{title}关联的工作中有 {len(pending)} 项未完成。" if pending
                 else f"没有查到{title}直接关联且尚未完成的工作。"]
        lines += [f"- {_clip(r['title'], 80)}" + (f"　截至 {r['end_date']}" if r.get("end_date") else "")
                  for r in pending[:5]]
        lines.append("这里只核对关联记录，无法据此判断故障是否仍在发生。")
        suggestions = ["帮我整理一下，周会上说", "整理成待办，给我确认"]
    else:
        lines = [title]
        if linked:
            lines.extend("【关联事件实际处理过程（已执行处置）】" + item for item in linked)
        else:
            lines.append("没有查到关联事件的实际处理记录，以下背景与经验正文均不代表已执行处置。")
        if background_entries:
            lines.extend(f"【关联事件原因与背景（非已执行处置）】「{b['title']}」：{b['meta']}" for b in background_entries)
        lines.append("【经验正文（一般建议与参考方法）】" + sanitize_text(note.content).strip()[:900])
        suggestions = ["现在还有相关的未完成工作吗？", "帮我整理一下，周会上说"]
    prior = state or {}
    next_state = {
        "tool": tool,
        "ids": [note.pk],
        "selected_notes": [note.pk],
        "project": note.project_id,
    }
    if prior.get("list_ids"):
        next_state["list_ids"] = list(prior["list_ids"])
    if prior.get("note_list"):
        next_state["note_list"] = list(prior["note_list"])
    return {"answer": "\n".join(lines), "citations": citations, "suggestions": suggestions, "scope": note.project.name,
            "state": next_state,
            "rows": rows, "pending": pending, "handled": linked}
