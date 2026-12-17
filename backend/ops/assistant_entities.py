"""Lightweight entity resolution for projects, active people, and meetings."""
import re
import time

from .models import Meeting, Person, Project

_CACHE = {"projects": (0.0, []), "people": (0.0, [])}
_CACHE_TTL = 5.0


def _cached_projects():
    now = time.monotonic()
    expires, rows = _CACHE["projects"]
    if now < expires:
        return rows
    rows = list(Project.objects.values_list("pk", "name"))
    rows.sort(key=lambda item: len(item[1]), reverse=True)
    _CACHE["projects"] = (now + _CACHE_TTL, rows)
    return rows


def _cached_people():
    now = time.monotonic()
    expires, rows = _CACHE["people"]
    if now < expires:
        return rows
    # Strictly read only id, username, first_name (never push_mobile/email/password).
    rows = list(Person.objects.filter(is_active=True).values_list("pk", "username", "first_name"))
    _CACHE["people"] = (now + _CACHE_TTL, rows)
    return rows


def invalidate_entity_cache():
    _CACHE["projects"] = (0.0, [])
    _CACHE["people"] = (0.0, [])


def resolve_person(question, *, hint=""):
    """Resolve an active person mentioned in question or planner hint. Never returns PII."""
    text = (hint or question or "").strip()
    if not text:
        return None, []
    lowered = text.lower()
    # Skip self-references ("我/本人/自己"); those belong to scope="mine".
    if hint and hint in ("我", "本人", "自己", "me", "mine"):
        return None, []

    people = _cached_people()
    exact = []
    partial = []
    # Sort longer display names first so "张小三" matches before "张三".
    candidates = sorted(
        people,
        key=lambda row: max(len(row[2] or ""), len(row[1] or "")),
        reverse=True,
    )
    for pk, username, first_name in candidates:
        name = (first_name or "").strip()
        login = (username or "").strip()
        if hint:
            h = hint.strip().lower()
            if h in (name.lower(), login.lower()):
                exact.append((pk, login, name or login))
            elif len(h) >= 2 and (h in name.lower() or h in login.lower()):
                partial.append((pk, login, name or login))
        else:
            # In free text, require >=2 chars for Chinese name or word-bounded login name (>=3 chars).
            if len(name) >= 2 and name.lower() in lowered:
                exact.append((pk, login, name))
            elif len(login) >= 3 and re.search(rf"(?<![A-Za-z0-9_]){re.escape(login.lower())}(?![A-Za-z0-9_])", lowered):
                exact.append((pk, login, name or login))

    matches = exact or partial
    if len(matches) == 1:
        pk, _, _ = matches[0]
        return Person.objects.only("id", "username", "first_name", "role", "is_active").filter(pk=pk, is_active=True).first(), []
    if len(matches) > 1:
        return None, [{"id": pk, "username": login, "name": label} for pk, login, label in matches[:5]]
    return None, []


def fuzzy_projects(phrase, limit=5):
    """Find projects by exact, substring, or ordered-character abbreviation match."""
    cleaned = re.sub(r"[\s「」《》“”？?。！!]+", "", (phrase or "")).lower()
    if len(cleaned) < 2:
        return []
    projects = Project.objects.values_list("pk", "name")
    exact, substr, abbr = [], [], []
    for pk, name in projects:
        low = name.lower()
        if low == cleaned:
            exact.append((pk, name))
        elif cleaned in low or low in cleaned:
            substr.append((pk, name))
        else:
            it = iter(low)
            if all(ch in it for ch in cleaned):
                abbr.append((pk, name))
    ranked = exact or substr or abbr
    return ranked[:limit]


def fuzzy_meetings(phrase, limit=5):
    """Find non-voided meetings by exact or substring match."""
    cleaned = re.sub(r"[\s「」《》“”？?。！!]+", "", (phrase or "")).lower()
    if len(cleaned) < 2:
        return []
    rows = Meeting.objects.filter(voided_at__isnull=True).order_by("-start_date", "-pk").values_list("pk", "title")
    exact, substr = [], []
    for pk, title in rows:
        low = (title or "").lower()
        if low == cleaned:
            exact.append((pk, title))
        elif cleaned in low:
            substr.append((pk, title))
    return (exact or substr)[:limit]


def resolve_person_strict(name):
    """Strictly resolve an explicitly specified person name/username. Never silently widens."""
    raw = (name or "").strip()
    if not raw:
        return "omitted", None, []
    low = raw.lower()
    if low in ("我", "本人", "自己", "me", "mine", "self"):
        return "self", None, []

    people = list(
        Person.objects.filter(is_active=True)
        .only("id", "username", "first_name", "role", "is_active")
        .order_by("pk")
    )
    exact = []
    partial = []
    for person in people:
        display = (person.first_name or "").strip()
        login = (person.username or "").strip()
        if low in (display.lower(), login.lower()):
            exact.append(person)
        elif len(low) >= 2 and (low in display.lower() or low in login.lower()):
            partial.append(person)
    matches = exact or partial
    if len(matches) == 1:
        return "ok", matches[0], []
    if len(matches) > 1:
        candidates = [
            {"id": p.pk, "username": p.username, "name": (p.first_name or p.username)}
            for p in matches[:5]
        ]
        return "ambiguous", None, candidates
    return "not_found", None, []


def resolve_project_strict(name):
    """Strictly resolve an explicitly specified project name. Never silently widens to all projects."""
    raw = (name or "").strip()
    if not raw:
        return "omitted", None, []
    cleaned = re.sub(r"[\s「」《》“”？?。！!]+", "", raw).lower()
    if not cleaned:
        return "not_found", None, []
    projects = list(
        Project.objects.filter(deleted_at__isnull=True)
        .select_related("group", "reporter")
        .order_by("pk")
    )
    exact = []
    with_project_suffix = []
    substr = []
    abbr = []
    for proj in projects:
        low = re.sub(r"[\s「」《》“”？?。！!]+", "", (proj.name or "")).lower()
        if low == cleaned:
            exact.append(proj)
        elif low and cleaned == low + "项目":
            with_project_suffix.append(proj)
        elif len(cleaned) >= 2 and cleaned in low:
            substr.append(proj)
        elif 2 <= len(cleaned) <= 6 and len(cleaned) < len(low):
            it = iter(low)
            if all(ch in it for ch in cleaned):
                abbr.append(proj)
    matches = exact or with_project_suffix or substr or abbr
    if len(matches) == 1:
        return "ok", matches[0], []
    if len(matches) > 1:
        candidates = [{"id": p.pk, "name": p.name} for p in matches[:5]]
        return "ambiguous", None, candidates
    return "not_found", None, []


def resolve_meeting_strict(title):
    """Strictly resolve an explicitly specified non-voided meeting title."""
    raw = (title or "").strip()
    if not raw:
        return "omitted", None, []
    cleaned = re.sub(r"[\s「」《》“”？?。！!]+", "", raw).lower()
    if not cleaned:
        return "not_found", None, []
    meetings = list(
        Meeting.objects.filter(voided_at__isnull=True)
        .select_related("host")
        .order_by("-start_date", "-pk")
    )
    exact = []
    substr = []
    for mtg in meetings:
        low = re.sub(r"[\s「」《》“”？?。！!]+", "", (mtg.title or "")).lower()
        if low == cleaned:
            exact.append(mtg)
        elif len(cleaned) >= 2 and cleaned in low:
            substr.append(mtg)
    matches = exact or substr
    if len(matches) == 1:
        return "ok", matches[0], []
    if len(matches) > 1:
        candidates = [{"id": m.pk, "title": m.title} for m in matches[:5]]
        return "ambiguous", None, candidates
    return "not_found", None, []
