import os
import time
from threading import Event, Thread

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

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


JIRA_STATUS_INTERVAL_SECONDS = 10 * 60


class Command(BaseCommand):
    help = "处理 Jira 同步任务。--once 排空现有任务后退出。"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **opts):
        event("worker", "worker.start")
        stop = Event()
        collector = None
        reminders = None
        if not opts["once"]:
            reminders = Thread(target=self.run_reminders, args=(stop,), daemon=True)
            reminders.start()
        if not opts["once"] and os.environ.get("OPS_INCIDENT_QUERY_URL"):
            collector = Thread(target=self.run_incidents, args=(stop,), daemon=True)
            collector.start()
        try:
            if opts["once"]:
                collect_initial_periods()
            self.run_queue(opts["once"])
        except Exception as exc:  # noqa: BLE001 - record fatal exceptions at the process boundary
            event("worker", "worker.crash", "ERROR", **exception_fields(exc))
            raise CommandError("Jira worker 异常退出，请查看项目 logs 目录") from None

        finally:
            stop.set()
            if collector is not None:
                collector.join(timeout=2)
            if reminders is not None:
                reminders.join(timeout=2)

    @staticmethod
    def run_reminders(stop):
        while not stop.wait(10):
            try:
                close_old_connections()
                process_due_rules()
            except Exception as exc:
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
                event("worker", "incident.collect_failed", "WARNING", **exception_fields(exc))
            finally:
                close_old_connections()
            stop.wait(2)

    def run_queue(self, once):
        next_refresh = 0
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
                refresh_gateway_statuses()
                refresh_statuses()
                next_refresh = now + JIRA_STATUS_INTERVAL_SECONDS
            if processed:
                continue
            if once:
                return
            time.sleep(2)
