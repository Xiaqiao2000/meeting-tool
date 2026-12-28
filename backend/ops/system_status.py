"""Local operational readings. Viewing the dashboard never contacts upstream services."""
from datetime import datetime, timedelta
import os
from pathlib import Path

from django.db import DatabaseError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .assistant_failures import known_diagnostic
from .http import endpoint, manager, permit, stamp
from .models import JiraJob, Person, ProjectNoteAttachment, RemediationJira, RuntimeStatus, SummaryPushRun
from .notes import STORAGE_KEY_RE, attachment_root
from .runtime_log import event
from .summary_push import gateway_url


VERSION = "ops-meetings r25"
LABELS = {
    "incident_collection": "事件采集",
    "jira_sync": "Jira 同步",
    "wecom_push": "企微推送",
    "assistant": "工具助手",
    "writing": "AI 写作",
    "background_jobs": "后台任务",
    "attachment_storage": "附件存储",
    "system_version": "系统版本",
}
SAFE_ERRORS = {
    "模型调用失败，已降级为本地检索",
    "AI 写作调用失败，已保留本地整理结果",
    "定时草稿扫描失败",
    "事件接口连接失败",
    "事件接口返回格式异常",
    "事件入库失败",
    "事件采集任务异常",
    "待办同步进程异常退出",
    "Jira 回查任务异常",
    "推送任务扫描失败",
}


def safe_error(error):
    if not error or error in SAFE_ERRORS or known_diagnostic(error):
        return error
    return "运行异常，请核对服务日志"


def record_status(key, *, error="", counts=None):
    """Replace one service's latest result. Never store request bodies, URLs or exception text."""
    now = timezone.now()
    data = {
        "last_run_at": now,
        "result": "failed" if error else "success",
        "counts": counts or {},
    }
    if error:
        data.update(last_failure_at=now, last_error=safe_error(error))
    else:
        data["last_success_at"] = now
    try:
        # Avoid locking the gap for a missing primary key on concurrent first writes.
        # Update only this outcome's fields so success and failure history coexist.
        with transaction.atomic():
            RuntimeStatus.objects.bulk_create(
                [RuntimeStatus(key=key, **data)], update_conflicts=True, update_fields=list(data),
            )
    except DatabaseError:
        # An observability write must not disrupt the normal response or trigger another dispatch.
        event("worker", "runtime_status.unavailable", "WARNING", service_key=key)


def item(key, state, summary, metrics, *, record=None, last_run=None, success=None, failure=None, error=""):
    if record:
        last_run = record.last_run_at
        success = record.last_success_at
        failure = record.last_failure_at
        error = safe_error(record.last_error)
    return {
        "key": key, "label": LABELS[key], "state": state, "summary": summary,
        "last_run_at": stamp(last_run), "last_success_at": stamp(success),
        "last_failure_at": stamp(failure), "last_error": error,
        "metrics": [{"label": label, "value": value} for label, value in metrics.items()],
    }


def collection_status(record):
    counts = record.counts if record else {}
    state, message = "idle", "尚未配置事件采集"
    if os.environ.get("OPS_INCIDENT_QUERY_URL"):
        if not record:
            message = "已配置，等待首次采集"
        elif record.result == "failed":
            state, message = "error", safe_error(record.last_error)
        elif counts.get("skipped"):
            state, message = "warning", "存在无效记录，请核对上游数据"
        else:
            state, message = "ok", "最近一次采集成功"
    return item("incident_collection", state, message, {
        "成功记录": counts.get("received", 0) - counts.get("skipped", 0),
        "新增关联": counts.get("added", 0), "跳过记录": counts.get("skipped", 0),
        "失败批次": counts.get("failed", 0),
    }, record=record)


def jira_status():
    from .jira import gateway_links
    from .jira_create_api import READBACK_FAILED

    linked, remediations = gateway_links()
    unread = linked.filter(sync_state="synced", sync_error=READBACK_FAILED).count()
    unread += remediations.filter(detail=READBACK_FAILED).count()
    counts = {"queued": 0, "running": 0, "failed": 0, "uncertain": 0}
    checked, succeeded, failed = [], [], []
    for model in (JiraJob, RemediationJira):
        for row in model.objects.values("state").annotate(total=Count("pk"), last=Max("updated_at")):
            state = row["state"]
            checked.append(row["last"])
            if state in counts:
                counts[state] += row["total"]
            if state in ("done", "synced"):
                succeeded.append(row["last"])
            elif state in ("failed", "uncertain"):
                failed.append(row["last"])
    if unread:
        state, message = "warning", "部分工单查单失败，请核对网关和同步队列"
    elif failed:
        state, message = "warning", "请核对同步失败和结果待确认的工单"
    elif checked:
        state, message = "ok", "当前没有同步异常"
    else:
        state, message = "idle", "暂无同步任务"
    return item("jira_sync", state, message, {
        "排队中": counts["queued"], "执行中": counts["running"],
        "失败": counts["failed"], "结果待确认": counts["uncertain"], "查单失败": unread,
    }, last_run=max(checked, default=None), success=max(succeeded, default=None),
        failure=max(failed, default=None), error=message if failed or unread else "")


def push_status(now):
    latest = SummaryPushRun.objects.order_by("-pk").first()
    results = SummaryPushRun.objects.aggregate(
        success=Max("finished_at", filter=Q(status="sent")),
        failure=Max("finished_at", filter=Q(status__in=["failed", "unknown"])),
        failed=Count("pk", filter=Q(status="failed", created_at__gte=now - timedelta(days=1))),
        unknown=Count("pk", filter=Q(status="unknown", created_at__gte=now - timedelta(days=1))),
    )
    missing = Person.objects.filter(is_active=True, role__in=["member", "sre"], push_mobile="").count()
    messages = {
        "sent": "网关已确认", "sending": "等待网关回执", "skipped": "已跳过",
        "failed": "发送失败", "unknown": "网关回执待确认",
    }
    state, message = "idle", "暂无发送记录"
    if latest:
        message = "最近一次推送" + messages.get(latest.status, "状态未知")
        state = "warning" if results["failed"] or results["unknown"] or missing else "ok"
        if latest.status == "failed":
            state = "error"
    if not gateway_url():
        state, message = "idle", "尚未配置有效的企微网关"
    return item("wecom_push", state, message, {
        "最近结果": messages.get(latest.status, "未知") if latest else "暂无记录",
        "近 24 小时失败": results["failed"], "近 24 小时待确认": results["unknown"],
        "在用联系人缺号": missing,
    }, last_run=latest and (latest.finished_at or latest.created_at), success=results["success"],
        failure=results["failure"], error="请在推送记录中核对回执" if results["failure"] else "")


def _model_service_status(key, record, *, idle_msg, ok_msg, fail_msg):
    from .assistant_settings import describe, snapshot

    stored, revision = snapshot()
    current = describe(stored, revision)
    if stored.get("changed_at") and record and record.last_run_at < datetime.fromisoformat(stored["changed_at"]):
        record = None
    if current["warning"]:
        state, message = "warning", "模型配置不可用，正在使用本地整理"
    elif not current["enabled"]:
        state, message = "idle", idle_msg
    elif not record:
        state, message = "idle", "已配置，等待首次模型调用"
    elif record.result == "failed":
        state, message = "warning", fail_msg
    else:
        state, message = "ok", ok_msg
    metrics = {"模型增强": "已配置" if current["enabled"] else "未启用"}
    if current["enabled"] and current["mode"] == "custom":
        active = {row["id"]: row["label"] for row in current["models"] if row["enabled"]}
        metrics.update({"已开放模型": len(active), "全站默认": active.get(current["default_id"], "未设置")})
        if record and record.counts.get("model_id") in active:
            metrics["最近调用"] = active[record.counts["model_id"]]
    return item(key, state, message, metrics, record=record)


def assistant_status(record):
    return _model_service_status(
        "assistant",
        record,
        idle_msg="站内速查（未启用模型）",
        ok_msg="最近一次问答调用成功",
        fail_msg="最近一次问答未完整采用模型回复，请核对下方原因",
    )


def writing_status(record):
    return _model_service_status(
        "writing",
        record,
        idle_msg="按记录整理（未启用模型）",
        ok_msg="最近一次写作调用成功",
        fail_msg="最近一次写作未完整采用模型生成，请核对下方原因",
    )


def jobs_status(records, now):
    worker = records.get("worker")
    jira_scan = records.get("jira_scan")
    reminders = records.get("push_scan")
    writing_jobs = records.get("writing_jobs")
    metrics = {}
    issues = []
    for row, label, optional in (
        (worker, "同步队列", False),
        (jira_scan, "Jira 回查", False),
        (reminders, "推送扫描", False),
        (writing_jobs, "定时草稿", True),
    ):
        result = "暂无记录"
        if row:
            if row.result == "failed":
                result = "异常"
                issues.append(safe_error(row.last_error))
            elif now - row.last_run_at > timedelta(minutes=10 if optional else 3):
                result = "超过 10 分钟未更新" if optional else "超过 3 分钟未更新"
                issues.append(label + result)
            else:
                result = "最近运行正常"
        metrics[label] = result
    rows = [row for row in (worker, jira_scan, reminders, writing_jobs) if row]
    if issues:
        state, message = "warning", "，".join(issues)
    elif worker and jira_scan and reminders:
        state, message = "ok", "后台任务最近运行正常"
    elif worker and reminders:
        state, message = "idle", "等待 Jira 回查首次上报"
    else:
        state, message = "idle", "等待后台任务上报"
    failure = max((r for r in rows if r.last_failure_at), key=lambda r: r.last_failure_at, default=None)
    return item("background_jobs", state, message, metrics,
                last_run=max((r.last_run_at for r in rows), default=None),
                success=max((r.last_success_at for r in rows if r.last_success_at), default=None),
                failure=failure and failure.last_failure_at, error=safe_error(failure.last_error) if failure else "")


def storage_status(now):
    # Never open or change attachments. Compare the storage index to regular files only.
    expected = dict(ProjectNoteAttachment.objects.values_list("storage_key", "size"))
    total = len(expected)
    used = bad_size = untracked = 0
    root = attachment_root()
    state, message = "ok", "附件与存储记录一致"
    try:
        if not root.exists() and not expected:
            state, message = "idle", "暂无附件，首次上传时创建目录"
        elif not os.access(root, os.R_OK | os.W_OK | os.X_OK):
            state, message = "error", "附件目录缺失或读写权限异常"
        else:
            with os.scandir(root) as entries:
                for entry in entries:
                    if not STORAGE_KEY_RE.fullmatch(entry.name) or not entry.is_file(follow_symlinks=False):
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                    used += size
                    if entry.name not in expected:
                        untracked += 1
                    elif expected.pop(entry.name) != size:
                        bad_size += 1
            if expected or bad_size or untracked:
                state, message = "warning", "附件与存储记录不一致，请核对备份"
    except OSError:
        state, message = "error", "无法读取附件目录"
    return item("attachment_storage", state, message, {
        "附件记录": total, "占用字节": used if state != "error" else "未知",
        "文件缺失": len(expected) if state != "error" else "未知",
        "大小异常": bad_size, "未登记文件": untracked,
    }, last_run=now, success=now if state == "ok" else None, failure=now if state == "error" else None,
        error=message if state == "error" else "")


def version_status():
    directory = Path(__file__).parent / "migrations"
    expected = {path.stem for path in directory.glob("[0-9][0-9][0-9][0-9]_*.py")}
    applied = MigrationRecorder(connection).migration_qs.filter(app="ops")
    recorded = dict(applied.values_list("name", "applied"))
    consistent = expected and expected == recorded.keys()
    latest = max(recorded.keys() & expected, default="")
    return item("system_version", "ok" if consistent else "warning",
                "程序与迁移记录一致" if consistent else "程序和迁移记录不一致，请核对升级步骤",
                {"程序": VERSION, "数据库迁移": latest[:4] or "暂无记录",
                 "待应用": len(expected - recorded.keys()), "额外迁移": len(recorded.keys() - expected)},
                last_run=max(recorded.values(), default=None))


@never_cache
@endpoint("GET")
def status(request, data):
    permit(manager(request.user))
    now = timezone.now()
    records = {row.key: row for row in RuntimeStatus.objects.all()}
    return {
        "checked_at": stamp(now),
        "items": [
            collection_status(records.get("incident_collection")),
            jira_status(),
            push_status(now),
            assistant_status(records.get("assistant")),
            writing_status(records.get("writing")),
            jobs_status(records, now),
            storage_status(now),
            version_status(),
        ],
    }
