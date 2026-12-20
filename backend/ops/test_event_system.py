from unittest.mock import patch

from django.test import TestCase

from .incident_collector import store_rows
from .models import EventRemediation, Incident, Person, Project, ProjectGroup, RemediationJira, RemediationTask


class EventSystemTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = Person.objects.create(username="event_owner", role="sre")
        cls.member = Person.objects.create(username="event_member")
        cls.project = Project.objects.create(
            name="系统采集测试", reporter=cls.owner, group=ProjectGroup.objects.get_or_create(kind="events", defaults={"name": "事件维护"})[0],
            event_system_ids=["POLL_A", "POLL_B"],
        )
        cls.project.followers.add(cls.member)
        cls.row = {"jiraKey": "INC-10", "eventReason": "事件测试"}
        store_rows([cls.row], "POLL_A", [cls.project.pk])
        cls.base = f"/api/projects/{cls.project.pk}/events/{cls.project.events.get().pk}"

    def setUp(self):
        self.client.force_login(self.owner)
        self.enterContext(patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG="mock-config"))
        self.enterContext(patch("ops.jira_create_api._config", return_value={"url": "mock-create"}))
        self.enterContext(patch("ops.jira_create_api._post", side_effect=AssertionError("禁止访问真实 Jira")))
        self.item = {
            "title": "核对整改记录", "assignee": self.member.username,
            "start_date": "2026-12-10", "end_date": "2026-12-15",
        }
        self.single = {"version": 0, "plan": "short", "index": 0, "item": self.item, "create_jira": True}
        self.options = {"category": "脚本开发"}

    def post(self, suffix, data, status=201):
        response = self.client.post(self.base + suffix, data, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:250])
        return response.json()

    def collect(self, **fields):
        counts = store_rows([{**self.row, **fields}], "POLL_B", [self.project.pk])
        self.assertEqual(counts, {"received": 1, "existing": 1, "added": 0, "skipped": 0})

    def manual_task(self):
        return self.post("/remediation/tasks", {
            "title": self.item["title"], "plan": "short", "assignee": self.member.username,
            "due_date": self.item["end_date"],
        })

    def test_collected_system_is_distinct_from_poll_ids_and_survives_partial_refresh(self):
        self.assertEqual(Incident.objects.get().system, "")
        self.collect(system="  PAYMENT  ")
        for fields in ({}, {"system": None}, {"system": "  "}, {"system": ""}):
            self.collect(**fields)
            self.assertEqual(Incident.objects.get().system, "PAYMENT")
        self.collect(system="LEDGER")
        event = self.client.get(self.base).json()
        self.assertEqual(event["system_ids"], ["POLL_A", "POLL_B"])
        self.assertEqual(event["system"], "LEDGER")
        self.assertEqual(self.client.get(f"/api/projects/{self.project.pk}/remediations").json()[0]["system"], "LEDGER")
        task = self.manual_task()
        detail = self.client.get(self.base + "/remediation").json()
        self.assertTrue(detail["jira_gateway"])
        self.assertTrue(detail["jira_create_configured"])
        for row in (detail["event"], task, detail["tasks"][0]):
            self.assertEqual(row["system"], "LEDGER")
        work, = self.client.get("/api/work-items", {"scope": "all", "kind": "short_remediation"}).json()
        self.assertEqual((work["id"], work["system"]), (task["id"], "LEDGER"))

    def test_manual_gateway_requires_selection_without_system_and_honors_override(self):
        task = self.manual_task()
        path = f"/remediation/tasks/{task['id']}/jira"
        options = {**self.options, "start_date": self.item["start_date"]}
        self.post(path, {"version": task["version"], "options": options}, 400)
        self.assertFalse(RemediationJira.objects.exists())
        self.collect(system="PAYMENT")
        request = {"version": task["version"], "options": {**options, "project_key": " ledger "}}
        self.post(path, request, 202)
        self.post(path, request, 202)
        job = RemediationJira.objects.get()
        self.assertEqual((job.jira_gateway, job.state, job.payload["project_key"]), (True, "queued", "LEDGER"))

    def test_manual_default_is_frozen_on_retry_after_system_changes(self):
        self.collect(system="PAYMENT")
        task = self.manual_task()
        path = f"/remediation/tasks/{task['id']}/jira"
        self.post(path, {"version": task["version"], "options": {
            **self.options, "start_date": self.item["start_date"],
        }}, 202)
        job = RemediationJira.objects.get()
        self.assertEqual(job.payload["project_key"], "PAYMENT")
        job.state = "failed"
        job.save(update_fields=["state"])
        self.collect(system="REPLACEMENT")
        self.post(path, {"retry": True}, 202)
        retry = RemediationJira.objects.get()
        self.assertEqual((retry.pk, retry.state, retry.payload), (job.pk, "queued", job.payload))

    def test_single_plan_item_validates_before_commit_and_queues_once(self):
        path = "/report/plan-item-task"
        data = {**self.single, "jira_options": self.options}
        before = EventRemediation.objects.get()
        self.post(path, data, 400)
        self.assertFalse(RemediationTask.objects.exists())
        self.assertFalse(RemediationJira.objects.exists())
        after = EventRemediation.objects.get()
        self.assertEqual((after.version, after.report_data), (before.version, before.report_data))
        self.collect(system="PAYMENT")
        result = self.post(path, data)
        self.assertTrue(result["jira_queued"])
        self.assertFalse(result["jira_bound"])
        self.post(path, data, 409)
        self.post(path, {**data, "version": result["detail"]["version"]}, 400)
        job = RemediationJira.objects.get()
        self.assertEqual((job.task_id, job.state, job.jira_gateway), (result["task"]["id"], "queued", True))
        self.assertEqual(job.payload["project_key"], "PAYMENT")
        self.assertEqual(job.payload["jira_assignee"], self.member.username)
        self.assertEqual(job.payload["reporter"], self.owner.username)
        self.assertEqual(job.payload["category"], self.options["category"])
        self.assertEqual(job.payload["start_date"], self.item["start_date"])
        self.assertEqual(job.payload["end_date"], self.item["end_date"])

    def test_batch_per_row_options_do_not_leak_and_invalid_row_rolls_back_all(self):
        self.collect(system="PAYMENT")
        row = {**self.item, "plan": "short", "create_jira": True}
        custom = {**self.options, "project_key": "LEDGER", "estimate_hours": "3"}
        tasks = [
            {**row, "jira_options": custom},
            {**row, "title": "更新监控", "jira_options": {**self.options, "project_key": "BAD-ID"}},
            {**row, "title": "验证结果", "create_jira": False},
        ]
        path = "/report/batch-tasks"
        version = EventRemediation.objects.get().version
        self.post(path, {"version": version, "tasks": tasks}, 400)
        self.assertFalse(RemediationTask.objects.exists())
        self.assertFalse(RemediationJira.objects.exists())
        self.assertEqual(EventRemediation.objects.get().version, version)
        tasks[1]["jira_options"] = self.options
        self.post(path, {"tasks": tasks}, 400)
        result = self.post(path, {"version": version, "tasks": tasks})
        self.assertEqual(result["detail"]["version"], version + 1)
        self.post(path, {"version": version, "tasks": tasks}, 409)
        self.assertEqual(RemediationTask.objects.count(), 3)
        self.assertEqual((result["created"], result["jira_queued"], result["jira_skipped"]), (3, 2, []))
        jobs = list(RemediationJira.objects.order_by("pk"))
        self.assertEqual([(j.payload["project_key"], j.payload["original_estimate"]) for j in jobs],
                         [("LEDGER", "3h"), ("PAYMENT", "2h")])
        self.assertTrue(all(j.jira_gateway and j.state == "queued" for j in jobs))

    def test_legacy_requests_without_gateway_options_keep_tasks_and_prompt(self):
        self.collect(system="PAYMENT")
        single = self.post("/report/plan-item-task", self.single)
        self.assertFalse(single["jira_queued"])
        self.assertTrue(single["jira_skipped_reason"])
        batch = self.post("/report/batch-tasks", {"tasks": [{**self.item, "plan": "long", "create_jira": True}]})
        self.assertEqual(batch["jira_queued"], 0)
        self.assertEqual(len(batch["jira_skipped"]), 1)
        self.assertEqual(RemediationTask.objects.count(), 2)
        self.assertFalse(RemediationJira.objects.exists())

    def test_existing_jira_key_binds_without_gateway_submission(self):
        data = {**self.single, "item": {**self.item, "jira_key": "EXISTING-12"}}
        result = self.post("/report/plan-item-task", data)
        self.assertTrue(result["jira_bound"])
        self.assertFalse(result["jira_queued"])
        job = RemediationJira.objects.get()
        self.assertEqual((job.jira_key, job.state, job.jira_gateway), ("EXISTING-12", "synced", False))

    def test_direct_adapter_still_queues_without_system_or_gateway_options(self):
        with patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG=""):
            result = self.post("/report/plan-item-task", self.single)
        self.assertTrue(result["jira_queued"])
        job = RemediationJira.objects.get()
        self.assertEqual((job.state, job.jira_gateway), ("queued", False))

    def test_gateway_worker_sends_selected_system_and_preserves_task_owner(self):
        from .remediation_jira import next_remediation_job

        self.collect(system="支付平台")
        data = {**self.single, "jira_options": {**self.options, "project_key": "PAY", "assignee": self.owner.username}}
        self.post("/report/plan-item-task", data)
        with patch("ops.jira_create_api._post", return_value={"key": "PAY-8"}) as send, \
                patch("ops.remediation_jira.refresh_gateway_issue"):
            self.assertTrue(next_remediation_job())
            self.assertFalse(next_remediation_job())
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1]["project_key"], "PAY")
        job = RemediationJira.objects.get()
        self.assertEqual((job.jira_key, job.state, job.task.assignee_id), ("PAY-8", "synced", self.member.pk))

    def test_no_gateway_address_or_nonmember_cannot_queue_report_jira(self):
        self.collect(system="PAY")
        outsider = Person.objects.create(username="external_member")
        self.post("/report/plan-item-task", {
            **self.single, "jira_options": {**self.options, "assignee": outsider.username}
        }, 400)
        with patch("ops.jira_create_api._config", return_value={"url": ""}):
            self.assertFalse(self.client.get(self.base + "/remediation").json()["jira_create_configured"])
            self.post("/report/plan-item-task", {**self.single, "jira_options": self.options}, 400)
        self.assertFalse(RemediationTask.objects.exists())
        self.assertFalse(RemediationJira.objects.exists())
