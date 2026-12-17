import json
import os
import socket
import ssl
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, get_ident
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from django.http import HttpResponse
from django.test import (
    Client,
    RequestFactory,
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import path

from . import runtime_log
from .assistant_failures import known_diagnostic, report_failure
from .jira import next_job, refresh_gateway_statuses
from .jira_client import JiraError
from .jira_create_api import CONFIG_ENV, create_url_configured
from .models import JiraJob, Milestone, Person, Project, Todo
from .request_log import RequestLog


def broken(request):
    raise RuntimeError("secret in exception message")


urlpatterns = [path("api/broken", broken)]


class LogFiles:
    def setUp(self):
        super().setUp()
        folder = self.enterContext(TemporaryDirectory())
        self.logs = Path(folder) / "logs"
        self.enterContext(patch.object(runtime_log, "LOG_DIR", self.logs))
        self.enterContext(patch.object(runtime_log, "_last_cleanup", {}))

    def entries(self, service):
        return [
            json.loads(line)
            for file in self.logs.glob(service + "-*.log")
            for line in file.read_text().splitlines()
        ]


class RuntimeFilesTests(LogFiles, SimpleTestCase):
    def test_assistant_failures_are_actionable_and_do_not_log_raw_errors(self):
        private = "private-canary"
        examples = [
            (URLError(TimeoutError(private)), "timeout"),
            (URLError(socket.gaierror(private)), "dns"),
            (ssl.SSLError(private), "tls"),
            (ConnectionRefusedError(private), "connect"),
            (ValueError(private), "response"),
        ]
        for status, code in ((401, "auth"), (403, "forbidden"), (402, "quota"), (404, "not_found"),
                             (429, "rate_limit"), (500, "upstream"), (504, "timeout"), (400, "request"),
                             (408, "timeout"), (413, "too_large"), (422, "parameters"), (503, "overloaded")):
            examples.append((HTTPError("https://example.invalid", status, private, {}, None), code))
        for error, category in examples:
            with self.subTest(category=category):
                message, ref = report_failure(
                    {"model": private, "api_key": private}, time.monotonic(),
                    scene="summary", action="polish", outcome="已保留本段原文", exc=error,
                )
                self.assertTrue(known_diagnostic(message))
                self.assertFalse(known_diagnostic(private + message))
                record = self.entries("worker")[-1]
                self.assertEqual(record["request_id"], ref)
                self.assertEqual(record["code"], category)
                self.assertEqual(record["http_status"], getattr(error, "code", None))
                for key in ("stage", "reason", "next_step", "outcome"):
                    self.assertTrue(record[key])
                self.assertNotIn(private, str(record) + message)
                self.assertNotIn("example.invalid", str(record) + message)

    def test_disk_error_preserves_log_and_warns_once_until_recovery(self):
        runtime_log.event("web", "first")
        write = os.write

        def partial(fd, line):
            return write(fd, line[:5])

        with patch.object(os, "write", partial), patch("sys.stderr") as stderr:
            runtime_log.event("web", "truncated")
            runtime_log.event("web", "truncated")
            self.assertEqual(
                sum("unavailable" in str(c) for c in stderr.write.call_args_list), 1
            )
        runtime_log.event("web", "recovered")
        self.assertEqual(
            [e["event"] for e in self.entries("web")], ["first", "recovered"]
        )

    def test_day_boundary_retention_size_and_private_mode(self):
        self.logs.mkdir()
        for day in ("2026-11-19", "2026-11-20"):
            (self.logs / f"web-{day}.log").write_text("old")
        other = self.logs / "worker-2026-11-19.log"
        other.touch()
        with patch.object(runtime_log, "datetime") as clock:
            clock.now.return_value = datetime(
                2026, 12, 3, 23, 59, tzinfo=runtime_log.LOCAL_TIME
            )
            runtime_log.event("web", "one")
            self.assertTrue((self.logs / "web-2026-11-20.log").exists())
            self.assertFalse((self.logs / "web-2026-11-19.log").exists())
            clock.now.return_value = datetime(
                2026, 12, 4, tzinfo=runtime_log.LOCAL_TIME
            )
            runtime_log.event("web", "two")
            self.assertEqual(
                [e["event"] for e in self.entries("web") if e["event"] == "two"],
                ["two"],
            )
            first = self.logs / "web-2026-12-03.log"
            self.assertTrue(first.exists())
            self.assertEqual(
                (self.logs / "web-2026-12-04.log").stat().st_mode & 0o777, 0o600
            )
            self.assertFalse((self.logs / "web-2026-11-20.log").exists())
            with patch.object(runtime_log, "ARCHIVE_BYTES", 1):
                runtime_log.prune("web", clock.now.return_value.date())
            self.assertFalse(first.exists())
            self.assertTrue(other.exists())

    @override_settings(ROOT_URLCONF=__name__)
    def test_repeated_500s_have_searchable_reference_and_safe_stack(self):
        client = Client(raise_request_exception=False)
        refs = []
        for _ in range(2):
            response = client.post(
                "/api/broken?password=secret-query", {"password": "secret-body"}
            )
            self.assertEqual(response.status_code, 500)
            refs.append(response.json()["error"].split()[-1])
            self.assertEqual(response.json()["reference"], refs[-1])
        self.assertEqual(refs[0], refs[1])
        entries = self.entries("web")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["request_id"], refs[0])
        self.assertEqual(entries[0]["error_type"], "RuntimeError")
        self.assertIn("broken", str(entries[0]["stack"]))
        self.assertNotIn("secret", json.dumps(entries))

    def test_success_slow_and_repeat_summary(self):
        middleware = RequestLog(lambda request: HttpResponse())
        request = RequestFactory().get("/api/session")
        with patch(
            "ops.request_log.time.monotonic",
            side_effect=[10, 10.1, 20, 23, 24, 27, 330, 330.1],
        ):
            for _ in range(4):
                middleware(request)
        entries = self.entries("web")
        self.assertEqual([e["event"] for e in entries], ["http.slow", "http.repeated"])
        self.assertEqual(entries[-1]["repeats"], 1)

    def test_config_warns_only_on_change(self):
        config = self.logs.parent / "gateway.json"
        with (
            patch.dict(os.environ, {CONFIG_ENV: str(config)}),
            patch("ops.jira_create_api._last_config", None),
        ):
            config.write_text("{}")
            for _ in range(10):
                self.assertFalse(create_url_configured())
            config.write_text('{"url":"https://example.invalid/create"}')
            self.assertTrue(create_url_configured())
        self.assertEqual([e["configured"] for e in self.entries("web")], [False, True])


class JiraLogTests(LogFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.person = Person.objects.create_user(username="operator", role="admin")
        project = Project.objects.create(name="project", reporter=self.person)
        self.milestone = Milestone.objects.create(title="milestone", project=project)
        self.client.force_login(self.person)

    def test_batch_reaches_worker_and_gateway_failure_reference_reaches_user(self):
        config = self.logs.parent / "gateway.json"
        config.write_text('{"url":"https://example.invalid/create"}')
        t = Todo.objects.create(
            title="hidden title",
            description="secret-body",
            milestone=self.milestone,
            assignee=self.person,
            start_date="2026-12-01",
            end_date="2026-12-02",
        )
        with patch.dict(os.environ, {CONFIG_ENV: str(config)}):
            response = self.client.post(
                "/api/jira/submit",
                {"todo_ids": [t.pk], "options": {str(t.pk): {"category": "应急支持"}}},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        ref = response.headers["X-Request-ID"]
        job = JiraJob.objects.get(todo=t)
        self.assertEqual(job.payload["_request_id"], ref)
        with patch(
            "ops.jira.create_issue",
            side_effect=JiraError("模拟失败", True, reason="transport"),
        ):
            self.assertTrue(next_job())
        t.refresh_from_db()
        self.assertIn(ref, t.sync_error)
        batch = next(e for e in self.entries("web") if e["event"] == "jira.batch")
        (result,) = self.entries("worker")
        self.assertEqual(batch["jobs_by_todo"][str(t.pk)], result["job_id"])
        self.assertEqual(result["request_id"], ref)
        self.assertEqual(result["gateway_request_id"], t.link_label.hex)
        self.assertEqual(result["reason"], "transport")
        self.assertNotIn("hidden title", str(result))
        self.assertNotIn("secret-body", str(result))

    def test_100_failures_one_summary_recovery_then_quiet(self):
        Todo.objects.bulk_create(
            [
                Todo(
                    title="fixture",
                    milestone=self.milestone,
                    assignee=self.person,
                    jira_gateway=True,
                    jira_key=f"FIX-{i}",
                )
                for i in range(1, 101)
            ]
        )
        with patch("ops.jira.RefreshSummary.previous_failures", set()):
            with patch(
                "ops.jira.issue_status",
                side_effect=JiraError("hidden", reason="http_503"),
            ):
                refresh_gateway_statuses()
            with patch("ops.jira.issue_status", return_value={"jira_status": "完成"}):
                refresh_gateway_statuses()
                refresh_gateway_statuses()
        report, recovered = self.entries("worker")
        self.assertEqual(report["failures"], {"http_503": 100})
        self.assertEqual(len(report["examples"]), 3)
        self.assertEqual(recovered["event"], "jira.refresh_recovered")
        self.assertEqual(recovered["changed"], 100)

    def test_busy_queue_refreshes_sdk_every_minute(self):
        from .management.commands import jira_worker

        times = iter([0, 59, 60, 119, 120, 599, 600, 659, 660])
        now = 0
        gateway_times, other_times = [], []

        def job(**kwargs):
            nonlocal now
            try:
                now = next(times)
            except StopIteration:
                raise KeyboardInterrupt
            return True

        with (
            patch.object(jira_worker, "close_old_connections"),
            patch.object(jira_worker, "time") as clock,
            patch.object(jira_worker, "next_job", side_effect=job),
            patch.object(jira_worker, "refresh_gateway_statuses", side_effect=lambda: gateway_times.append(now)),
            patch.object(jira_worker, "refresh_statuses", side_effect=lambda: other_times.append(now)),
            self.assertRaises(KeyboardInterrupt),
        ):
            clock.monotonic.side_effect = lambda: now
            jira_worker.Command().run_queue(once=False)
        self.assertEqual(other_times, [0, 60, 120, 599, 659])
        self.assertEqual(gateway_times, [])  # Production queries have their own minute timer.

    def test_gateway_rounds_start_one_minute_apart_and_do_not_queue_missed_ticks(self):
        from .management.commands import jira_worker

        now = 0
        starts = []
        durations = iter([5, 75, 2])
        stop = Event()

        def scan(*args):
            nonlocal now
            starts.append(now)
            now += next(durations)
            if len(starts) == 3:
                stop.set()

        def wait(seconds):
            nonlocal now
            self.assertGreaterEqual(seconds, 0)
            now += seconds
            return stop.is_set()

        with (
            patch.object(jira_worker, "close_old_connections"),
            patch.object(jira_worker, "time") as clock,
            patch.object(stop, "wait", side_effect=wait),
            patch.object(jira_worker, "refresh_gateway_statuses", side_effect=scan),
        ):
            clock.monotonic.side_effect = lambda: now
            jira_worker.Command.run_gateway(stop)
        self.assertEqual(starts, [0, 60, 135])

    def test_gateway_pool_is_bounded_replenishes_on_completion_and_writes_on_caller(self):
        Todo.objects.bulk_create([
            Todo(title="fixture", milestone=self.milestone, assignee=self.person,
                 jira_gateway=True, jira_key=f"TEST-{i}", sync_state="synced")
            for i in range(15)
        ])
        lock, window, slow = Lock(), Event(), Event()
        main = get_ident()
        active = peak = 0
        seen = set()

        def query(key):
            nonlocal active, peak
            self.assertNotEqual(main, get_ident())
            with lock:
                self.assertNotIn(key, seen)
                seen.add(key)
                active += 1
                peak = max(peak, active)
                index = len(seen)
                if index == 4:
                    window.set()
                if index == 5:
                    slow.set()
            try:
                self.assertTrue(window.wait(3))
                if index == 1:
                    self.assertTrue(slow.wait(3))
                    raise JiraError("unavailable", reason="transport")
                return {"jira_status": "已核查"}
            finally:
                with lock:
                    active -= 1

        with patch("ops.jira.issue_status", side_effect=query):
            refresh_gateway_statuses()
        self.assertEqual((peak, len(seen)), (4, 15))
        self.assertEqual(Todo.objects.filter(jira_status="已核查").count(), 14)
        self.assertEqual(Todo.objects.exclude(sync_error="").count(), 1)
        self.assertEqual(self.entries("worker")[0]["failures"], {"transport": 1})


# The gateway thread commits heartbeats on a separate connection. Flush them after the test.
class IdleWorkerTests(LogFiles, TransactionTestCase):
    def test_idle_worker_is_quiet(self):
        from .management.commands.jira_worker import Command

        elapsed = 0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds
            if elapsed >= 1800:
                raise KeyboardInterrupt

        clock = Mock()
        clock.monotonic.side_effect = lambda: elapsed
        clock.sleep.side_effect = advance
        with (
            patch("ops.management.commands.jira_worker.time", clock),
            self.assertRaises(KeyboardInterrupt),
        ):
            Command().handle(once=False)
        self.assertEqual(clock.sleep.call_count, 900)
        self.assertEqual([e["event"] for e in self.entries("worker")], ["worker.start"])
