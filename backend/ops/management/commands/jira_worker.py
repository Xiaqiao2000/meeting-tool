import os
import time
from threading import Event, Thread

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from ops import audit_retention
from ops.incident_collector import collect_incidents, collect_initial_periods
from ops.models import Audit
from ops.jira import (
    RefreshSummary,
    next_job,
    refresh_gateway_statuses,
    refresh_statuses,
)
from ops.remediation_jira import next_remediation_job
from ops.runtime_log import event, exception_fields
from ops.summary_push import process_due_rules
from ops.system_status import record_status


JIRA_STATUS_INTERVAL_SECONDS = 60
HEARTBEAT_SECONDS = 60


class Command(BaseCommand):
    help = "处理 Jira 同步任务。--once 排空现有任务后退出。"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **opts):
        event("worker", "worker.start")
        stop = Event()
        gateway = None
        collector = None
        reminders = None
        retention = None
        writing = None
        if not opts["once"]:
            gateway = Thread(target=self.run_gateway, args=(stop,), daemon=True)
            gateway.start()
            reminders = Thread(target=self.run_reminders, args=(stop,), daemon=True)
            reminders.start()
            retention = Thread(target=self.run_retention, args=(stop,), daemon=True)
            retention.start()
            writing = Thread(target=self.run_writing, args=(stop,), daemon=True)
            writing.start()
        if not opts["once"] and os.environ.get("OPS_INCIDENT_QUERY_URL"):
            collector = Thread(target=self.run_incidents, args=(stop,), daemon=True)
            collector.start()
        try:
            if opts["once"]:
                collect_initial_periods()
            self.run_queue(opts["once"])
        except Exception as exc:  # noqa: BLE001 - record fatal exceptions at the process boundary
            record_status("worker", error="待办同步进程异常退出")
            event("worker", "worker.crash", "ERROR", **exception_fields(exc))
            raise CommandError("Jira worker 异常退出，请查看项目 logs 目录") from None

        finally:
            stop.set()
            if gateway is not None:
                gateway.join(timeout=2)
            if writing is not None:
                writing.join(timeout=2)
            if collector is not None:
                collector.join(timeout=2)
            if reminders is not None:
                reminders.join(timeout=2)
            if retention is not None:
                retention.join(timeout=2)

    @staticmethod
    def run_writing(stop):
        from ops.writing_jobs import run_due

        next_heartbeat = 0
        while not stop.wait(60):
            try:
                close_old_connections()
                run_due(stop)
                now = time.monotonic()
                if now >= next_heartbeat:
                    record_status("writing_jobs")
                    next_heartbeat = now + HEARTBEAT_SECONDS
            except Exception as exc:
                record_status("writing_jobs", error="定时写作扫描失败")
                next_heartbeat = 0
                event("worker", "writing.scan_failed", "ERROR", **exception_fields(exc))
            finally:
                close_old_connections()

    @staticmethod
    def run_retention(stop):
        completed = None
        wait = 60
        while not stop.wait(wait):
            wait = 60
            try:
                close_old_connections()
                days, version = audit_retention.policy()
                current = (timezone.localdate(), version)
                if not days or current == completed:
                    continue
                count = audit_retention.clean_batch(version)
                if count:
                    event("worker", "audit.cleaned", deleted=count)
                if count < audit_retention.BATCH_SIZE:
                    completed = current
                else:
                    wait = 2
            except Exception as exc:
                event("worker", "audit.cleanup_failed", "ERROR", **exception_fields(exc))
            finally:
                close_old_connections()

    @staticmethod
    def run_reminders(stop):
        next_heartbeat = 0
        while not stop.wait(10):
            try:
                close_old_connections()
                process_due_rules()
                now = time.monotonic()
                if now >= next_heartbeat:
                    record_status("push_scan")
                    next_heartbeat = now + HEARTBEAT_SECONDS
            except Exception as exc:
                record_status("push_scan", error="推送任务扫描失败")
                next_heartbeat = 0
                event("worker", "summary_push.scan_failed", "ERROR", **exception_fields(exc))
            finally:
                close_old_connections()

    @staticmethod
    def run_incidents(stop):
        next_regular = next_pending_scan = 0
        last_audit = None
        while not stop.is_set():
            started = time.monotonic()
            try:
                close_old_connections()
                newest = Audit.objects.order_by("-pk").values_list("pk", flat=True).first()
                # A periodic rescan also sees transactions that committed out of PK order.
                if newest != last_audit or started >= next_pending_scan:
                    collect_initial_periods()
                    last_audit = newest
                    next_pending_scan = started + 60
                if started >= next_regular:
                    collect_incidents()
                    next_regular = started + 1800
            except Exception as exc:  # noqa: BLE001 - keep the polling thread available after an unexpected failure
                record_status("incident_collection", error="事件采集任务异常", counts={"failed": 1})
                event("worker", "incident.collect_failed", "WARNING", **exception_fields(exc))
            finally:
                close_old_connections()
            stop.wait(2)

    @staticmethod
    def run_gateway(stop):
        # One coordinator per worker. Slow rounds cannot overlap or queue missed ticks.
        while not stop.is_set():
            started = time.monotonic()
            failed = True
            try:
                close_old_connections()
                failed = refresh_gateway_statuses(stop)
                if not stop.is_set():
                    record_status("jira_scan")
            except Exception as exc:
                record_status("jira_scan", error="Jira 回查任务异常")
                event("worker", "jira.refresh_failed", "ERROR", source="gateway", **exception_fields(exc))
            finally:
                close_old_connections()
            remaining = started + JIRA_STATUS_INTERVAL_SECONDS - time.monotonic()
            # Avoid starting another round immediately on an already overloaded gateway.
            stop.wait(JIRA_STATUS_INTERVAL_SECONDS if failed and remaining <= 0 else max(0, remaining))

    def run_queue(self, once):
        next_refresh = next_heartbeat = 0
        readbacks = RefreshSummary("readback")
        next_summary = time.monotonic() + 300
        while True:
            close_old_connections()
            processed = next_job(readbacks=readbacks)
            processed = next_remediation_job() or processed
            if readbacks.checked and (not processed or time.monotonic() >= next_summary):
                readbacks.finish()
                readbacks = RefreshSummary("readback")
                next_summary = time.monotonic() + 300
            now = time.monotonic()
            if now >= next_refresh and (not once or not processed):
                if once:
                    refresh_gateway_statuses()
                # Keep SDK reads serialized with local SDK edits and transitions.
                refresh_statuses()
                next_refresh = now + JIRA_STATUS_INTERVAL_SECONDS
            if not once and now >= next_heartbeat:
                record_status("worker")
                next_heartbeat = now + HEARTBEAT_SECONDS
            if processed:
                continue
            if once:
                return
            time.sleep(2)
