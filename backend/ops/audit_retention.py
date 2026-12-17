"""Site-wide audit retention, independent of business histories and service logs."""

from collections import Counter, defaultdict
from datetime import timedelta
import os
from pathlib import Path
from uuid import uuid4

from django.core import signing
from django.db import transaction
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .http import Problem, dedicated_admin, endpoint, local_date_bounds, manager, permit, positive_query_int, require
from .models import Audit, Person, WorkHistory
from .site_files import private_path, write_private

SALT = "ops.audit.retention.v1"
MAX_DAYS = 36500
BATCH_SIZE = 250
STALE = "保留设置或日期已变化，请重新加载后再确认"
INVALID = "保留期限须为 1 至 36500 的整数天"


def file_path():
    return private_path("audit-retention", ".policy", "OPS_AUDIT_RETENTION_DIR")


def policy():
    path = file_path()
    try:
        with path.open("rb") as f:
            raw = f.read(1024)
        # The macOS worker has a separate Django secret. Only the policy
        # verifier needs the management origin's signing key.
        key_path = os.environ.get("OPS_AUDIT_RETENTION_KEY_FILE")
        key = Path(key_path).read_text().strip() if key_path else None
        if key_path and not key:
            raise ValueError
        data = signing.loads(raw.decode("ascii"), salt=SALT, key=key, fallback_keys=[])
        days = data["days"]
        if days is not None and not (type(days) is int and 1 <= days <= MAX_DAYS):
            raise ValueError
        return days, data["version"]
    except FileNotFoundError:
        if not path.exists():
            return None, "default"
        raise Problem("找不到审计策略签名文件，自动清理已暂停", 503)
    except (OSError, signing.BadSignature, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise Problem("无法读取审计保留设置，自动清理已暂停，请核对配置文件和站点密钥", 503) from exc


def cutoff(days):
    if days is None:
        return None
    first = timezone.localdate() - timedelta(days=days - 1)
    return local_date_bounds(first, first)[0]


def visible_audits():
    start = cutoff(policy()[0])
    return Audit.objects.filter(at__gte=start) if start else Audit.objects.all()


def expired(start):
    # An initial collection request doubles as a work item until it is processed.
    return Audit.objects.filter(at__lt=start).exclude(action="initial_collect", result="queued")


def describe(days, version):
    start = cutoff(days)
    return {"days": days, "version": version, "keep_from": timezone.localdate(start).isoformat() if start else ""}


@never_cache
@endpoint("GET POST")
def settings_view(request, data):
    permit(manager(request.user))
    if request.method == "GET":
        days, version = policy()
        response = describe(days, version)
        if "preview_days" in request.GET:
            dedicated_admin(request)
            preview = positive_query_int(request.GET["preview_days"], "preview_days")
            require(1 <= preview <= MAX_DAYS, INVALID)
            start = cutoff(preview)
            response["preview"] = {"keep_from": timezone.localdate(start).isoformat(),
                                   "count": expired(start).count()}
        return response

    with transaction.atomic():
        dedicated_admin(request, lock=True)
        require(set(data) == {"days", "version", "keep_from", "confirmed"} and data["confirmed"] is True,
                "请确认保留期限和清理范围")
        days = data["days"]
        require(days is None or (type(days) is int and 1 <= days <= MAX_DAYS), INVALID)
        previous, version = policy()
        updated = describe(days, uuid4().hex)
        require(data["version"] == version and data["keep_from"] == updated["keep_from"], STALE, 409)
        if days == previous:
            return describe(previous, version)
        Audit.objects.create(actor=request.user.username, action="retention", object_type="AuditRetention",
                             object_id="site", before={"days": previous}, after={"days": days})
        content = signing.dumps({"days": days, "version": updated["version"]}, salt=SALT).encode("ascii")
        write_private(file_path(), content, "无法保存审计保留期限，请核对目录权限")
        return updated


def _positive_id(value):
    text = str(value)
    return int(text) if text.isdecimal() and len(text) <= 19 and 0 < int(text) < 2**63 else None


def _preserve_business_facts(rows):
    """Retain only facts consumed by the product, never the actor or the audit envelope."""
    from .knowledge import preserve_revisions

    preserve_revisions(rows)
    latest = {}
    collected = defaultdict(Counter)
    for row in rows:
        pk = _positive_id(row.object_id)
        if row.action == "initial_collect" and row.object_type == "Project" and pk:
            collected[pk]["total"] += 1
            if row.result in ("failed", "skipped"):
                collected[pk][row.result] += 1
        if row.result != "success":
            continue
        after = row.after if isinstance(row.after, dict) else {}
        project = _positive_id(after.get("project_id"))
        if row.object_type == "ProjectSummary" and row.action in ("create", "update") and pk:
            key = "summary_at", pk
        elif project and (row.object_type in ("ProjectSummary", "EventRemediation") or
                          (row.object_type == "Meeting" and row.action in ("report", "conclusion"))):
            key = "activity", project
        else:
            continue
        if key not in latest or latest[key][0] < row.at:
            latest[key] = row.at, project

    for (kind, pk), (at, project) in latest.items():
        previous = WorkHistory.objects.filter(kind=kind, record_id=pk).first()
        if not previous:
            WorkHistory.objects.create(kind=kind, record_id=pk, project_id=project, at=at, snapshot={})
        elif previous.at < at:
            previous.at = at
            previous.save(update_fields=["at"])
    for pk, counts in collected.items():
        row, _ = WorkHistory.objects.get_or_create(kind="collect_end", record_id=pk,
                                                   defaults={"at": timezone.now(), "snapshot": {}})
        row.snapshot = dict(Counter(row.snapshot) + counts)
        row.save(update_fields=["snapshot"])


@transaction.atomic
def clean_batch(version):
    # Use the same DB lock as the settings endpoint. Recheck the current policy
    # inside each transaction so a concurrent extension protects remaining rows.
    if not Person.objects.select_for_update().filter(username="admin").exists():
        return 0
    days, current = policy()
    if not days or version != current:
        return 0
    candidates = expired(cutoff(days)).order_by("pk")
    ids = list(candidates.values_list("pk", flat=True)[:BATCH_SIZE])
    if not ids:
        return 0
    rows = list(candidates.filter(pk__in=ids).select_for_update())
    _preserve_business_facts(rows)
    count, _ = Audit.objects.filter(pk__in=[row.pk for row in rows]).delete()
    return count
