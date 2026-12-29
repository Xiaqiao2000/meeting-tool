from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

from django.db import connections
from django.test import Client, TransactionTestCase
from django.utils import timezone

from .models import Audit, JiraJob, Milestone, Person, Project, ProjectEvent, ProjectGroup, RemediationJira, Todo


class ConcurrentVerificationTests(TransactionTestCase):
    def setUp(self):
        lead = Person.objects.create_user("lead", role="sre")
        project = Project.objects.create(name="核实操作", reporter=lead)
        milestone = Milestone.objects.create(project=project, title="事项")
        todo = Todo.objects.create(milestone=milestone, title="核实", assignee=lead,
                                   sync_state="uncertain", jira_gateway=True)
        JiraJob.objects.create(todo=todo, action="create", state="uncertain", verify_only=True,
                               payload={"title": todo.title, "project_key": "TEST", "jira_assignee": lead.username,
                                        "description": "", "reporter": lead.username, "category": "应急支持",
                                        "original_estimate": "2h", "start_date": "2026-02-01", "end_date": "2026-02-02"})
        self.url = f"/api/jira/verification/{todo.pk}"
        self.clients = [Client(), Client()]
        for client in self.clients:
            client.force_login(lead)
        self.token = self.client_token()

    def client_token(self):
        response = self.clients[0].get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.json()["token"]

    def race(self, decisions):
        barrier = Barrier(2)

        def submit(i):
            try:
                barrier.wait(timeout=10)
                return self.clients[i].post(self.url, {**decisions[i], "confirmed": True},
                                            content_type="application/json").status_code
            finally:
                connections.close_all()

        with patch("ops.jira_verification.create_url_configured", return_value=True):
            with ThreadPoolExecutor(max_workers=2) as pool:
                return sorted(pool.map(submit, range(2)))

    def test_two_resubmits_cannot_queue_the_same_request_twice(self):
        decision = {"action": "resubmit", "token": self.token}
        self.assertEqual(self.race([decision, decision]), [202, 409])
        self.assertEqual(Audit.objects.filter(action="jira_verify").count(), 1)
        job = JiraJob.objects.get()
        self.assertEqual((job.state, job.verify_only, job.todo.sync_state), ("queued", False, "queued"))

    def test_link_racing_resubmit_commits_only_one_decision(self):
        issue = {"jira_key": "TEST-44", "title": "核实", "jira_status": "待处理",
                 "jira_assignee_name": "测试", "request_matched": False}
        with patch("ops.jira_verification.verification_issue", return_value=issue):
            link = self.clients[0].post(self.url, {"action": "lookup", "token": self.token, "jira_key": "TEST-44"},
                                        content_type="application/json").json()
        codes = self.race([{"action": "resubmit", "token": self.token},
                           {"action": "link", "token": link["token"], "jira_key": "TEST-44"}])
        self.assertIn(codes, ([200, 409], [202, 409]))
        self.assertEqual(Audit.objects.filter(action="jira_verify").count(), 1)
        job = JiraJob.objects.get()
        self.assertEqual((job.state, job.todo.sync_state, job.todo.jira_key),
                         ("done", "synced", "TEST-44") if codes[0] == 200 else ("queued", "queued", None))

    def test_resubmit_is_rejected_while_request_id_is_being_checked(self):
        started, release = Event(), Event()

        def gateway(*args):
            started.set()
            self.assertTrue(release.wait(timeout=10))
            return {"jira_key": "TEST-44", "title": "核实", "jira_status": "待处理",
                    "jira_assignee_name": "测试", "request_matched": True}

        def lookup():
            try:
                return self.clients[0].post(self.url, {"action": "lookup", "token": self.token, "jira_key": "TEST-44"},
                                            content_type="application/json").status_code
            finally:
                connections.close_all()

        with patch("ops.jira_verification.verification_issue", side_effect=gateway), \
                patch("ops.jira_verification.create_url_configured", return_value=True), \
                ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(lookup)
            try:
                self.assertTrue(started.wait(timeout=10))
                status = self.clients[1].post(self.url, {"action": "resubmit", "token": self.token,
                                               "confirmed": True}, content_type="application/json").status_code
            finally:
                release.set()
            self.assertEqual(status, 409)
            self.assertEqual(response.result(), 200)
        self.assertEqual(JiraJob.objects.get().state, "uncertain")
        self.assertEqual(self.clients[1].get(self.url).json()["reported_key"], "TEST-44")

    def test_cross_project_ordinary_and_remediation_links_cannot_claim_same_issue(self):
        lead = Person.objects.get(username="lead")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        project = Project.objects.create(name="事件", reporter=lead, group=group)
        event = ProjectEvent.objects.create(project=project, title="事件", recorder=lead)
        manual_url = f"/api/projects/{project.pk}/events/{event.pk}/report/plan-item-task"
        day = timezone.localdate().isoformat()
        issue = {"jira_key": "TEST-44", "title": "核实", "jira_status": "待处理",
                 "jira_assignee_name": "测试", "request_matched": False}
        with patch("ops.jira_verification.verification_issue", return_value=issue):
            checked = self.clients[0].post(self.url, {"action": "lookup", "token": self.token, "jira_key": "TEST-44"},
                                           content_type="application/json").json()
        requests = [
            (self.url, {"action": "link", "confirmed": True, "token": checked["token"], "jira_key": "TEST-44"}),
            (manual_url, {"plan": "short", "item": {"title": "加固", "assignee": lead.username,
                                                    "start_date": day, "end_date": day, "jira_key": "TEST-44"}}),
        ]
        barrier = Barrier(2)

        def submit(i):
            try:
                url, data = requests[i]
                barrier.wait(timeout=10)
                return self.clients[i].post(url, data, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(submit, range(2)))
        self.assertIn(codes, ([200, 409], [409, 201]))
        self.assertEqual(Todo.objects.filter(jira_key="TEST-44").count() +
                         RemediationJira.objects.filter(jira_key="TEST-44").count(), 1)
        self.assertEqual(Audit.objects.filter(action="jira_verify").count(), int(codes[0] == 200))
        self.assertEqual(JiraJob.objects.get().state, "done" if codes[0] == 200 else "uncertain")
