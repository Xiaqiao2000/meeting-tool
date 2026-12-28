from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from django.db import OperationalError, connection, connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from .incident_collector import collect_incidents, collect_initial_periods
from .jira_create_api import READBACK_FAILED
from .management.commands import jira_worker
from .models import (
    Audit, EventRemediation, JiraJob, Milestone, Person, Project, ProjectEvent, ProjectGroup,
    ProjectNote, ProjectNoteAttachment, RemediationJira, RemediationTask, RuntimeStatus,
    SummaryPushRule, SummaryPushRun, Todo,
)
from .system_status import record_status


class RuntimeStatusTests(TestCase):
    path = "/api/system/status"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "attachments"
        self.enterContext(self.settings(OPS_NOTE_ATTACHMENT_DIR=self.root))
        self.enterContext(patch.dict(os.environ, OPS_INCIDENT_QUERY_URL="", OPS_ROBOT_URL="",
                                     ASSISTANT_LLM_URL="", ASSISTANT_LLM_API_KEY=""))
        self.admin = Person.objects.create(username="admin", role="admin")
        self.sre = Person.objects.create(username="sre", role="sre")
        self.project = Project.objects.create(name="测试项目", reporter=self.sre)
        self.client.force_login(self.sre)

    def readings(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("private-marker", response.content.decode())
        result = response.json()
        self.assertEqual([row["key"] for row in result["items"]], [
            "incident_collection", "jira_sync", "wecom_push", "assistant", "writing", "background_jobs",
            "attachment_storage", "system_version",
        ])
        self.assertTrue(result["checked_at"])
        return {row["key"]: row for row in result["items"]}

    @staticmethod
    def metrics(row):
        return {field["label"]: field["value"] for field in row["metrics"]}

    def test_role_revocation_and_uncached_local_checks(self):
        with (patch("ops.assistant._open_gateway") as model,
              patch("ops.incident_collector.request_incidents") as incidents,
              patch("ops.summary_push.send_text") as robot):
            status = self.readings()
            self.assertEqual(status["system_version"]["state"], "ok")
            self.assertEqual(status["assistant"]["state"], "idle")
            self.assertEqual(status["attachment_storage"]["state"], "idle")
            self.assertFalse(self.root.exists())
            self.assertFalse(RuntimeStatus.objects.exists())
            model.assert_not_called()
            incidents.assert_not_called()
            robot.assert_not_called()
        Person.objects.filter(pk=self.sre.pk).update(role="member")
        self.assertEqual(self.client.get(self.path).status_code, 403)
        for role in ("pending", "leader", "admin"):
            Person.objects.filter(pk=self.sre.pk).update(role=role)
            self.assertEqual(self.client.get(self.path).status_code, 403)
        self.client.force_login(self.admin)
        self.readings()
        self.assertEqual(self.client.post(self.path, {}, content_type="application/json").status_code, 405)
        Person.objects.filter(pk=self.admin.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.path).status_code, 401)

    def test_storage_counts_and_discrepancies_do_not_expose_files(self):
        note = ProjectNote.objects.create(project=self.project, title="private-marker", author=self.sre)
        self.root.mkdir()
        key = "a" * 32 + ".txt"
        ProjectNoteAttachment.objects.create(note=note, uploader=self.sre, filename="private-marker",
                                             size=2, storage_key=key, content_type="text/plain")
        path = self.root / key
        path.write_bytes(b"ok")
        reading = self.readings()["attachment_storage"]
        self.assertEqual(reading["state"], "ok")
        self.assertEqual(self.metrics(reading)["占用字节"], 2)
        path.write_bytes(b"changed")
        self.assertEqual(self.metrics(self.readings()["attachment_storage"])["大小异常"], 1)
        path.rename(self.root / ("b" * 32 + ".txt"))
        reading = self.readings()["attachment_storage"]
        self.assertEqual(reading["state"], "warning")
        self.assertEqual(self.metrics(reading)["文件缺失"], 1)
        self.assertEqual(self.metrics(reading)["未登记文件"], 1)
        with patch("ops.system_status.os.scandir", side_effect=PermissionError("private-marker")):
            self.assertEqual(self.readings()["attachment_storage"]["state"], "error")

    def test_readback_failure_appears_in_status_and_filters_but_is_not_a_failed_creation(self):
        ms = Milestone.objects.create(title="进度", project=self.project)
        task = Todo.objects.create(milestone=ms, assignee=self.sre, title="private-marker", jira_gateway=True,
                                   jira_key="DEMO-8", sync_state="synced", sync_error=READBACK_FAILED)
        JiraJob.objects.create(todo=task, action="create", state="done")
        row = self.readings()["jira_sync"]
        self.assertEqual(row["state"], "warning")
        self.assertEqual(self.metrics(row)["查单失败"], 1)
        self.assertEqual(self.metrics(row)["失败"], 0)
        url = "/api/work-items?filter=jira_error"
        self.assertEqual([t["id"] for t in self.client.get(url).json()], [task.pk])
        Todo.objects.filter(pk=task.pk).update(sync_error="")
        self.assertEqual(self.readings()["jira_sync"]["state"], "ok")
        self.assertEqual(self.client.get(url).json(), [])

    def test_jira_and_push_aggregate_both_queues_without_exposing_payloads(self):
        ms = Milestone.objects.create(title="进度", project=self.project)
        task = Todo.objects.create(milestone=ms, assignee=self.sre, title="private-marker")
        for state in ("queued", "done", "uncertain"):
            JiraJob.objects.create(todo=task, action="create", state=state, detail="private-marker")
        event = ProjectEvent.objects.create(project=self.project, title="private-marker")
        case = EventRemediation.objects.create(owner=self.sre, manual_event=event)
        for state in ("queued", "failed"):
            fix = RemediationTask.objects.create(remediation=case, plan="short", assignee=self.sre, title="test")
            RemediationJira.objects.create(task=fix, jira_gateway=True, state=state, detail="private-marker",
                                           payload={"description": "private-marker"})
        rule = SummaryPushRule.objects.create(group_id="private-marker", time=time(8), weekdays=[1])
        for state in ("sent", "unknown", "failed"):
            SummaryPushRun.objects.create(rule=rule, dispatch_key=state, status=state, detail="private-marker",
                                          finished_at=timezone.now())
        Person.objects.create(username="private-marker", role="member", push_mobile="private-marker")
        Person.objects.create(username="inactive", role="member", is_active=False)
        with patch.dict(os.environ, OPS_ROBOT_URL="https://private-marker.invalid/"):
            status = self.readings()
        self.assertEqual(status["jira_sync"]["state"], "warning")
        jira = self.metrics(status["jira_sync"])
        self.assertEqual((jira["排队中"], jira["失败"], jira["结果待确认"]), (2, 1, 1))
        push = self.metrics(status["wecom_push"])
        self.assertEqual((push["近 24 小时失败"], push["近 24 小时待确认"], push["在用联系人缺号"]), (1, 1, 1))
        self.assertEqual(status["wecom_push"]["state"], "error")

    @patch.dict(os.environ, OPS_INCIDENT_QUERY_URL="http://private-marker.invalid")
    @patch("ops.incident_collector.request_incidents")
    def test_collection_periodic_initial_manual_and_recovery(self, fetch):
        self.project.group, _ = ProjectGroup.objects.get_or_create(kind="events", defaults={"name": "生产事件"})
        self.project.event_system_ids = ["SYS", "ERR"]
        self.project.save()
        fetch.side_effect = [[{"jiraKey": "DATA-1"}, {}], TimeoutError("private-marker")]
        collect_incidents()
        result = self.readings()["incident_collection"]
        self.assertEqual(result["state"], "error")
        self.assertEqual(self.metrics(result), {"成功记录": 1, "新增关联": 1, "跳过记录": 1, "失败批次": 1})
        self.assertEqual(result["last_error"], "事件接口连接失败")
        Audit.objects.create(action="initial_collect", result="queued", object_type="Project",
                             object_id=str(self.project.pk), actor="sre",
                             after={"system_id": "SYS", "start_date": "2026-01-01", "end_date": "2026-01-02"})
        fetch.side_effect = ValueError("private-marker")
        collect_initial_periods()
        self.assertEqual(self.readings()["incident_collection"]["last_error"], "事件接口返回格式异常")
        fetch.side_effect = None
        fetch.return_value = [{"jiraKey": "DATA-2"}]
        response = self.client.post(f"/api/projects/{self.project.pk}/events/collect", {
            "system_id": "SYS", "start_time": "2026-01-01T00:00:00", "end_time": "2026-01-02T00:00:00",
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        result = self.readings()["incident_collection"]
        self.assertEqual(result["state"], "ok")
        self.assertTrue(result["last_success_at"])
        self.assertTrue(result["last_failure_at"])
        self.assertEqual(RuntimeStatus.objects.count(), 1)

    @patch.dict(os.environ, ASSISTANT_LLM_URL="http://private-marker.invalid", ASSISTANT_LLM_API_KEY="private-marker")
    def test_assistant_fallback_recovery_and_unavailable_status_table(self):
        def ask():
            return self.client.post("/api/assistant/ask", {"question": "如何创建会议"},
                                    content_type="application/json").json()

        self.assertEqual(self.readings()["assistant"]["state"], "idle")
        from .assistant_test_gateway import chat_answer, mock_gateway
        self.enterContext(patch("ops.assistant._probe_first_model", return_value="mock"))
        with mock_gateway([TimeoutError("private-marker")], config=False):
            self.assertEqual(ask()["mode"], "offline")
        self.assertEqual(self.readings()["assistant"]["state"], "warning")
        with mock_gateway([chat_answer("成功"), chat_answer("成功")], config=False):
            self.assertEqual(ask()["mode"], "llm")
            with patch.object(RuntimeStatus.objects, "bulk_create", side_effect=OperationalError("private-marker")) as save:
                self.assertEqual(ask()["mode"], "llm")
                save.assert_called_once()
        result = self.readings()["assistant"]
        self.assertEqual(result["state"], "ok")
        self.assertTrue(result["last_failure_at"])
        self.assertEqual(RuntimeStatus.objects.count(), 1)
        self.assertNotIn("private-marker", json.dumps(list(RuntimeStatus.objects.values()), default=str))

    def test_heartbeat_updates_preserve_opposite_outcome_and_other_keys(self):
        record_status("worker", counts={"checked": 1})
        success = RuntimeStatus.objects.get(pk="worker").last_success_at
        record_status("worker", error="待办同步进程异常退出", counts={"failed": 1})
        failed = RuntimeStatus.objects.get(pk="worker")
        self.assertEqual(failed.last_success_at, success)
        self.assertEqual(failed.last_failure_at, failed.last_run_at)
        self.assertEqual((failed.result, failed.counts), ("failed", {"failed": 1}))
        record_status("jira_scan")
        record_status("worker", counts={"checked": 2})
        recovered = RuntimeStatus.objects.get(pk="worker")
        self.assertEqual(recovered.last_success_at, recovered.last_run_at)
        self.assertEqual(recovered.last_failure_at, failed.last_failure_at)
        self.assertEqual(recovered.last_error, "待办同步进程异常退出")
        self.assertEqual((recovered.result, recovered.counts), ("success", {"checked": 2}))
        self.assertEqual(RuntimeStatus.objects.get(pk="jira_scan").counts, {})

    def test_jobs_wait_for_first_jira_scan_then_report_stale_heartbeat(self):
        record_status("worker")
        record_status("push_scan")
        jobs = self.readings()["background_jobs"]
        self.assertEqual(jobs["state"], "idle")
        self.assertEqual(self.metrics(jobs)["Jira 回查"], "暂无记录")
        record_status("jira_scan")
        self.assertEqual(self.readings()["background_jobs"]["state"], "ok")
        RuntimeStatus.objects.filter(key="jira_scan").update(last_run_at=timezone.now() - timedelta(minutes=4))
        jobs = self.readings()["background_jobs"]
        self.assertEqual(jobs["state"], "warning")
        self.assertIn("Jira 回查", jobs["summary"])

    def test_gateway_scan_reports_failure_cools_down_and_recovers(self):
        record_status("worker")
        record_status("push_scan")
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with (patch.object(jira_worker, "close_old_connections"),
              patch.object(jira_worker, "time") as clock,
              patch.object(jira_worker, "refresh_gateway_statuses", side_effect=ValueError("private-marker"))):
            clock.monotonic.side_effect = [0, 75]
            jira_worker.Command.run_gateway(stop)
        stop.wait.assert_called_once_with(60)
        jobs = self.readings()["background_jobs"]
        self.assertEqual(jobs["state"], "warning")
        self.assertEqual(jobs["summary"], "Jira 回查任务异常")
        stop.is_set.side_effect = [False, False, True]
        with (patch.object(jira_worker, "close_old_connections"),
              patch.object(jira_worker, "refresh_gateway_statuses", return_value=False)):
            jira_worker.Command.run_gateway(stop)
        jobs = self.readings()["background_jobs"]
        self.assertEqual(jobs["state"], "ok")
        self.assertEqual(self.metrics(jobs)["Jira 回查"], "最近运行正常")

    def test_heartbeat_scan_failure_and_recovery(self):
        stop = Mock()
        stop.wait.side_effect = [False, False, True]
        with (patch.object(jira_worker, "close_old_connections"),
              patch.object(jira_worker, "process_due_rules", side_effect=[ValueError("private-marker"), None])):
            jira_worker.Command.run_reminders(stop)
        record_status("worker")
        record_status("jira_scan")
        jobs = self.readings()["background_jobs"]
        self.assertEqual(jobs["state"], "ok")
        self.assertEqual(jobs["last_error"], "推送任务扫描失败")
        self.assertTrue(jobs["last_failure_at"])
        RuntimeStatus.objects.filter(key="worker").update(last_run_at=timezone.now() - timedelta(minutes=4))
        self.assertEqual(self.readings()["background_jobs"]["state"], "warning")
        record_status("worker", error="private-marker")
        self.assertNotIn("private-marker", RuntimeStatus.objects.get(key="worker").last_error)
        self.assertEqual(self.readings()["background_jobs"]["state"], "warning")

    @patch.dict(os.environ, ASSISTANT_LLM_URL="http://private-marker.invalid", ASSISTANT_LLM_API_KEY="private-marker")
    def test_assistant_writing_and_writing_jobs_statuses_are_independent(self):
        record_status("assistant", counts={"model_id": "m1"})
        record_status("writing", error="AI 写作调用失败，已保留本地整理结果", counts={"model_id": "m2"})
        record_status("worker")
        record_status("jira_scan")
        record_status("push_scan")
        record_status("writing_jobs")
        status = self.readings()
        self.assertEqual(status["assistant"]["state"], "ok")
        self.assertEqual(status["writing"]["state"], "warning")
        self.assertEqual(status["background_jobs"]["state"], "ok")
        self.assertEqual(self.metrics(status["background_jobs"])["定时草稿"], "最近运行正常")
        record_status("writing_jobs", error="定时草稿扫描失败")
        status = self.readings()
        self.assertEqual(status["assistant"]["state"], "ok")
        self.assertEqual(status["background_jobs"]["state"], "warning")
        self.assertEqual(self.metrics(status["background_jobs"])["定时草稿"], "异常")


class ConcurrentHeartbeatTests(TransactionTestCase):
    def test_two_initial_heartbeats_insert_without_locking_missing_keys(self):
        # Synchronize immediately before the inserts, after any lock reads.
        ready = Barrier(2)

        def write(key):
            statements = []

            def coordinate(execute, sql, params, many, context):
                if RuntimeStatus._meta.db_table in sql:
                    statements.append(sql)
                    if sql.startswith("INSERT"):
                        ready.wait(timeout=5)
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(coordinate):
                    record_status(key)
                return statements
            finally:
                connections.close_all()

        keys = ("worker", "jira_scan")
        with patch("ops.system_status.event") as warning, ThreadPoolExecutor(max_workers=2) as pool:
            calls = list(pool.map(write, keys))
        warning.assert_not_called()
        self.assertCountEqual(RuntimeStatus.objects.values_list("key", flat=True), keys)
        for statements in calls:
            self.assertEqual(len(statements), 1)
            self.assertNotIn("FOR UPDATE", statements[0])
