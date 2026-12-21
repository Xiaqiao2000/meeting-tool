"""Multi-user concurrency & MySQL row-locking stress tests (optimistic version lock + deadlock prevention)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading
from unittest.mock import patch

from django.db import connections
from django.test import Client, TransactionTestCase
from django.utils import timezone

from .incident_collector import store_incident
from .test_jira_fixture import with_local_jira
from .models import Milestone, Person, Project, ProjectGroup, RemediationJira, RemediationTask, Todo


class MultiUserConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.sre1 = Person.objects.create(username="conc_sre1", first_name="并发SRE一", role="sre")
        self.sre2 = Person.objects.create(username="conc_sre2", first_name="并发SRE二", role="sre")
        self.member1 = Person.objects.create(username="conc_dev1", first_name="研发甲", role="member")
        self.member2 = Person.objects.create(username="conc_dev2", first_name="研发乙", role="member")

        self.std_group, _ = ProjectGroup.objects.get_or_create(name="并发测试标准组", defaults={"kind": "standard", "order": 90})
        self.ev_group, _ = ProjectGroup.objects.get_or_create(kind="events", defaults={"name": "事件维护", "order": 1})

        self.std_proj = Project.objects.create(name="并发测试标准项目", reporter=self.sre1, group=self.std_group)
        self.std_proj.followers.add(self.sre1, self.sre2, self.member1, self.member2)
        self.ms = Milestone.objects.create(project=self.std_proj, title="并发里程碑", order=1)
        self.todo = Todo.objects.create(milestone=self.ms, title="初始待办", assignee=self.member1, priority="high")

        self.ev_proj1 = Project.objects.create(name="并发事件组A", reporter=self.sre1, group=self.ev_group, event_system_ids=["SYS-A"])
        self.ev_proj1.followers.add(self.sre1, self.sre2)
        self.ev_proj2 = Project.objects.create(name="并发事件组B", reporter=self.sre2, group=self.ev_group, event_system_ids=["SYS-B"])
        self.ev_proj2.followers.add(self.sre1, self.sre2)

        now = timezone.now()
        store_incident("SYS-A", [self.ev_proj1.pk], "CONC-INC-001", {"reason": "并发测试故障A", "handle_process": "1、重启恢复", "occurred_at": now})
        store_incident("SYS-B", [self.ev_proj2.pk], "CONC-INC-002", {"reason": "并发测试故障B", "handle_process": "1、切换恢复", "occurred_at": now})
        self.ev1 = self.ev_proj1.events.get()
        self.ev2 = self.ev_proj2.events.get()

    def _run_parallel(self, n, fn):
        barrier = threading.Barrier(n)

        def wrapped(idx):
            try:
                barrier.wait(timeout=10)
                return fn(idx)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=n) as ex:
            return list(ex.map(wrapped, range(n)))

    def test_concurrent_same_todo_patch_enforces_optimistic_lock_without_500(self):
        version = self.todo.version

        def worker(idx):
            cli = Client()
            cli.force_login(self.sre1 if idx % 2 == 0 else self.sre2)
            resp = cli.patch(
                f"/api/todos/{self.todo.pk}",
                {"version": version, "title": f"并发修改-{idx}"},
                content_type="application/json",
            )
            return resp.status_code

        codes = self._run_parallel(8, worker)
        self.assertEqual(codes.count(200), 1, f"expected 1 success, got {codes}")
        self.assertEqual(codes.count(409), 7, f"expected 7 clean 409 conflicts, got {codes}")
        self.assertNotIn(500, codes)

    @with_local_jira
    def test_concurrent_single_plan_item_confirm_creates_exactly_one_task(self):
        today = timezone.localdate().isoformat()
        due = (timezone.localdate() + timedelta(days=5)).isoformat()
        cli0 = Client()
        cli0.force_login(self.sre1)
        det = cli0.get(f"/api/projects/{self.ev_proj1.pk}/events/{self.ev1.pk}/remediation").json()
        ver = det["version"]

        def worker(idx):
            cli = Client()
            cli.force_login(self.sre1 if idx % 2 == 0 else self.sre2)
            resp = cli.post(
                f"/api/projects/{self.ev_proj1.pk}/events/{self.ev1.pk}/report/plan-item-task",
                {
                    "version": ver,
                    "plan": "short",
                    "index": 0,
                    "item": {
                        "title": "并发点击确定的整改事项",
                        "assignee": self.member1.username,
                        "start_date": today,
                        "end_date": due,
                        "priority": "high",
                        "jira_key": "",
                    },
                    "create_jira": True,
                },
                content_type="application/json",
            )
            return resp.status_code

        codes = self._run_parallel(6, worker)
        self.assertEqual(codes.count(201), 1, f"expected 1 created, got {codes}")
        self.assertTrue(all(c in (201, 409, 400) for c in codes), f"unexpected codes: {codes}")
        self.assertEqual(RemediationTask.objects.filter(remediation__incident__jira_key="CONC-INC-001").count(), 1)
        self.assertEqual(RemediationJira.objects.count(), 1)

    @patch("ops.incident_report.gateway_enabled", return_value=True)
    @patch("ops.incident_report.create_url_configured", return_value=True)
    def test_replayed_gateway_batch_only_queues_once(self, configured, gateway):
        today = timezone.localdate().isoformat()
        url = f"/api/projects/{self.ev_proj1.pk}/events/{self.ev1.pk}/report/batch-tasks"
        data = {
            "version": self.ev1.incident.remediation.version,
            "tasks": [{
                "title": "核对告警覆盖", "plan": "short", "assignee": self.sre1.username,
                "start_date": today, "due_date": today, "create_jira": True,
                "jira_options": {"category": "脚本开发", "project_key": "PAY", "assignee": self.sre2.username},
            }],
        }

        def worker(idx):
            client = Client()
            client.force_login(self.sre1 if idx % 2 else self.sre2)
            return client.post(url, data, content_type="application/json").status_code

        self.assertCountEqual(self._run_parallel(4, worker), [201, 409, 409, 409])
        self.assertEqual(RemediationTask.objects.count(), 1)
        self.assertEqual(RemediationJira.objects.get().payload["project_key"], "PAY")

    def test_concurrent_cross_project_batch_tasks_opposite_assignees_no_deadlock(self):
        today = timezone.localdate().isoformat()
        due = (timezone.localdate() + timedelta(days=7)).isoformat()

        def worker(idx):
            cli = Client()
            if idx % 2 == 0:
                cli.force_login(self.sre1)
                url = f"/api/projects/{self.ev_proj1.pk}/events/{self.ev1.pk}/report/batch-tasks"
                assignees = (self.member1.username, self.member2.username)
            else:
                cli.force_login(self.sre2)
                url = f"/api/projects/{self.ev_proj2.pk}/events/{self.ev2.pk}/report/batch-tasks"
                assignees = (self.member2.username, self.member1.username)
            resp = cli.post(
                url,
                {
                    "tasks": [
                        {"plan": "short", "title": f"任务A-{idx}", "assignee": assignees[0], "priority": "high", "start_date": today, "due_date": due, "create_jira": False},
                        {"plan": "long", "title": f"任务B-{idx}", "assignee": assignees[1], "priority": "medium", "start_date": today, "due_date": due, "create_jira": False},
                    ]
                },
                content_type="application/json",
            )
            return resp.status_code

        codes = self._run_parallel(6, worker)
        self.assertTrue(all(c == 201 for c in codes), f"expected all 201 without deadlock, got {codes}")
        self.assertEqual(RemediationTask.objects.count(), 12)

    def test_concurrent_duplicate_manual_jira_key_across_events_cleanly_rejected(self):
        today = timezone.localdate().isoformat()
        due = (timezone.localdate() + timedelta(days=5)).isoformat()
        shared_jira = "CONC-DUP-JIRA-777"

        def worker(idx):
            cli = Client()
            if idx == 0:
                cli.force_login(self.sre1)
                url = f"/api/projects/{self.ev_proj1.pk}/events/{self.ev1.pk}/report/plan-item-task"
            else:
                cli.force_login(self.sre2)
                url = f"/api/projects/{self.ev_proj2.pk}/events/{self.ev2.pk}/report/plan-item-task"
            resp = cli.post(
                url,
                {
                    "plan": "short",
                    "index": 0,
                    "item": {
                        "title": f"绑定同一Jira-{idx}",
                        "assignee": self.member1.username,
                        "start_date": today,
                        "end_date": due,
                        "priority": "high",
                        "jira_key": shared_jira,
                    },
                    "create_jira": True,
                },
                content_type="application/json",
            )
            return resp.status_code

        codes = self._run_parallel(2, worker)
        self.assertEqual(codes.count(201), 1, f"expected exactly 1 bind, got {codes}")
        self.assertTrue(all(c in (201, 400, 409) for c in codes), f"unexpected 500 or error: {codes}")
        self.assertEqual(RemediationJira.objects.filter(jira_key=shared_jira).count(), 1)
