from unittest.mock import patch

from django.test import TestCase

from .incident_collector import store_rows
from .test_jira_fixture import with_local_jira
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

    def save_plan(self):
        return self.client.patch(self.base + "/report", {
            "version": 0, "scenario": "演练现象", "handling": "演练处置", "long_plan_items": [],
            "short_plan_items": [{**self.item, "priority": "urgent"}, {**self.item, "title": "第二条"},
                                 {**self.item, "title": "已有单号", "jira_key": "TEST-88"}],
        }, content_type="application/json").json()

    def duplicate_plans(self, bound_idx):
        same = [{**self.item, "assignee": who.username} for who in (self.owner, self.member)]
        saved = self.client.patch(self.base + "/report", {
            "version": 0, "short_plan_items": same, "long_plan_items": [],
        }, content_type="application/json").json()
        args = {**self.single, "version": saved["version"], "index": bound_idx,
                "item": {**same[bound_idx], "jira_key": "EXIST-77"}}
        return self.post("/report/plan-item-task", args)["detail"]

    def test_same_title_cannot_rebind_deleted_assignee_to_another_row(self):
        data = self.duplicate_plans(0)
        res = self.client.patch(self.base + "/remediation",
                                {"version": data["version"], "short_plan": data["short_plan"].splitlines()[1]},
                                content_type="application/json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(EventRemediation.objects.get().short_plan, data["short_plan"])

    def test_same_title_can_remove_unbound_row_before_bound_assignee(self):
        data = self.duplicate_plans(1)
        res = self.client.patch(self.base + "/report",
                                {"version": data["version"], "short_plan": data["short_plan"].splitlines()[1]},
                                content_type="application/json")
        self.assertEqual(res.status_code, 200)
        row, = res.json()["report_data"]["short_plan_items"]
        self.assertEqual((row["task_id"], row["assignee"], row["jira_key"]),
                         (RemediationTask.objects.get().pk, self.member.username, "EXIST-77"))

    def test_initial_ai_batch_materializes_text_and_deleted_task_does_not_block_plain_edit(self):
        suggestion = self.post("/report/ai-tasks", {}, 200)["tasks"][0]
        self.assertEqual(suggestion["plan"], "short")
        batch = self.post("/report/batch-tasks", {"version": 0, "tasks": [{**suggestion, "create_jira": False}]})
        self.assertIn(suggestion["title"], batch["detail"]["short_plan"])
        row = RemediationTask.objects.get()
        result = self.client.delete(self.base + f"/remediation/tasks/{row.pk}", {"version": row.version},
                                    content_type="application/json")
        self.assertEqual(result.status_code, 204)
        refreshed = self.client.get(self.base + "/remediation").json()
        self.assertNotIn("task_id", refreshed["report_data"]["short_plan_items"][0])
        res = self.client.patch(self.base + "/remediation",
                                {"version": refreshed["version"], "short_plan": "替换已删除的任务"},
                                content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["report_data"]["short_plan_items"][0]["title"], "替换已删除的任务")

    def test_plain_editor_recognizes_jira_key_added_by_background_worker(self):
        self.collect(system="PAY")
        plan = self.save_plan()
        data = self.post("/report/plan-item-task", {**self.single, "version": plan["version"],
                                                    "jira_options": self.options})["detail"]
        RemediationJira.objects.update(state="synced", jira_key="PAY-42")
        lines = data["short_plan"].splitlines()
        lines[0] += "｜Jira：PAY-42"
        res = self.client.patch(self.base + "/remediation",
                                {"version": data["version"], "short_plan": "\n".join(lines)},
                                content_type="application/json")
        self.assertEqual(res.status_code, 200)
        row = res.json()["report_data"]["short_plan_items"][0]
        self.assertEqual((row["task_id"], row["jira_key"]), (RemediationTask.objects.get().pk, "PAY-42"))

    def test_no_sdk_config_blocks_ordinary_and_remediation_jira_before_queueing(self):
        from .models import JiraJob, Milestone, Todo
        project = Project.objects.create(name="普通项目", reporter=self.owner)
        todo = Todo.objects.create(title="普通任务", assignee=self.owner,
                                   milestone=Milestone.objects.create(title="测试阶段", project=project))
        task = self.manual_task()
        with patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG="", OPS_JIRA_CONFIG=""):
            rows = self.client.post("/api/jira/submit", {"todo_ids": [todo.pk]}, content_type="application/json").json()
            self.assertEqual(rows[0]["state"], "failed")
            self.assertIn("配置", rows[0]["error"])
            self.post(f"/remediation/tasks/{task['id']}/jira", {"version": task["version"]}, 400)
            self.assertFalse(self.client.get("/api/jira/create-options").json()["create_url_configured"])
            self.assertFalse(JiraJob.objects.exists())
            self.assertFalse(RemediationJira.objects.exists())

    def test_malformed_direct_config_is_unavailable_without_hiding_events(self):
        from tempfile import NamedTemporaryFile
        with NamedTemporaryFile(mode="w") as conf:
            conf.write('{"baseUrl": 1}')
            conf.flush()
            with patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG="", OPS_JIRA_CONFIG=conf.name):
                self.assertFalse(self.client.get("/api/jira/create-options").json()["create_url_configured"])
                self.assertFalse(self.client.get(self.base + "/remediation").json()["jira_create_configured"])

    @with_local_jira
    def test_removing_direct_config_blocks_retries_for_both_queues(self):
        from .models import JiraJob, Milestone, Todo
        project = Project.objects.create(name="普通项目", reporter=self.owner)
        todo = Todo.objects.create(title="普通任务", assignee=self.owner,
                                   milestone=Milestone.objects.create(title="测试阶段", project=project))
        task = self.manual_task()
        path = f"/remediation/tasks/{task['id']}/jira"
        payload = {"todo_ids": [todo.pk]}
        rows = self.client.post("/api/jira/submit", payload, content_type="application/json").json()
        self.assertEqual(rows[0]["state"], "queued")
        self.assertEqual(self.post(path, {"version": task["version"]}, 202)["state"], "queued")
        Todo.objects.filter(pk=todo.pk).update(sync_state="failed")
        JiraJob.objects.update(state="failed")
        RemediationJira.objects.update(state="failed")
        with patch.dict("os.environ", OPS_JIRA_CONFIG=""):
            rows = self.client.post("/api/jira/retry", payload, content_type="application/json").json()
            self.assertEqual(rows[0]["state"], "failed")
            self.assertIn("配置", rows[0]["error"])
            self.post(path, {"retry": True}, 400)
        self.assertEqual(JiraJob.objects.get().state, "failed")
        self.assertEqual(RemediationJira.objects.get().state, "failed")

    def test_plain_text_edit_and_regeneration_preserve_link_priority_and_jira(self):
        plan = self.save_plan()
        created = self.post("/report/plan-item-task", {
            **self.single, "version": plan["version"],
            "item": {**self.item, "priority": "urgent", "jira_key": "TEST-91"},
        })
        data = created["detail"]
        for path in ("/remediation", "/report"):
            result = self.client.patch(self.base + path, {
                "version": data["version"], "short_plan": data["short_plan"] + "\n增加一项检查",
            }, content_type="application/json")
            self.assertEqual(result.status_code, 200, result.content[:200])
            data = result.json()
            row = data["report_data"]["short_plan_items"][0]
            self.assertEqual((row.get("task_id"), row["priority"], row["jira_key"]),
                             (created["task"]["id"], "urgent", "TEST-91"))
        conflict = self.client.patch(self.base + "/remediation", {
            "version": data["version"], "short_plan": "不能静默覆盖已关联记录"
        }, content_type="application/json")
        self.assertEqual(conflict.status_code, 409)
        data = self.post("/report/ai-draft", {"version": data["version"], "model_id": "local"}, 200)
        self.assertEqual(data["report_data"]["short_plan_items"][0]["task_id"], created["task"]["id"])
        self.assertEqual(RemediationTask.objects.count(), 1)

    def test_single_and_batch_share_bindings_and_skip_existing_jira(self):
        self.collect(system="PAY")
        plan = self.save_plan()
        first = self.post("/report/plan-item-task", {**self.single, "version": plan["version"], "jira_options": self.options})
        draft = self.post("/report/ai-tasks", {"model_id": "local"}, 200)
        self.assertEqual([row["title"] for row in draft["tasks"]], ["第二条"])
        row, = draft["tasks"]
        self.assertEqual(row["plan_index"], 1)
        payload = {**row, "title": "用户微调第二条", "jira_options": self.options}
        batch = self.post("/report/batch-tasks", {"version": first["detail"]["version"], "tasks": [payload]})
        data = batch["detail"]
        items = data["report_data"]["short_plan_items"]
        self.assertEqual(items[0]["task_id"], first["task"]["id"])
        self.assertEqual(items[1]["task_id"], RemediationTask.objects.get(title=payload["title"]).pk)
        self.assertEqual(self.post("/report/ai-tasks", {"model_id": "local"}, 200)["tasks"], [])
        self.post("/report/batch-tasks", {"version": data["version"], "tasks": [payload]}, 409)
        self.post("/report/plan-item-task", {**self.single, "index": 1, "version": data["version"],
                                             "item": {**self.item, "title": "第二条"}}, 400)
        self.assertEqual(RemediationJira.objects.count(), 2)
        self.assertEqual(RemediationTask.objects.count(), 2)

    def test_model_draft_cannot_assign_task_or_jira_links(self):
        suggestion = {**self.item, "jira_key": "NOTREAL-321", "task_id": 667}
        with patch("ops.incident_report._resolve_llm", return_value={"name": "simulated"}), \
                patch("ops.incident_report.model_selection.identity", return_value={"model_label": "simulated"}), \
                patch("ops.incident_report._run_llm_json", return_value={"short_plan_items": [suggestion]}):
            data = self.post("/report/ai-draft", {"version": 0}, 200)
        self.assertEqual(data["report_data"]["generated_by"], "ai")
        row, = EventRemediation.objects.get().report_data["short_plan_items"]
        self.assertNotIn("task_id", row)
        self.assertEqual((row["title"], row["jira_key"]), (self.item["title"], ""))
        self.assertFalse(RemediationJira.objects.exists())

    def test_model_suggestions_use_saved_owner_dates_and_binding_even_when_reordered(self):
        self.save_plan()
        result = {"tasks": [{"source": 1, "title": "方案二", "plan_index": 2, "plan": "long"},
                            {"source": 0, "title": "方案一", "assignee": "unknown", "due_date": "bad"}]}
        with patch("ops.incident_report._resolve_llm", return_value={"name": "simulated"}), \
                patch("ops.incident_report.model_selection.identity", return_value={"model_label": "simulated"}), \
                patch("ops.incident_report._run_llm_json", return_value=result):
            data = self.post("/report/ai-tasks", {}, 200)
        self.assertEqual(data["generated_by"], "ai")
        self.assertEqual([(row["plan_index"], row["title"]) for row in data["tasks"]], [(0, "方案一"), (1, "方案二")])
        for row in data["tasks"]:
            self.assertEqual((row["assignee"], row["plan"], row["start_date"], row["due_date"]),
                             (self.member.username, "short", self.item["start_date"], self.item["end_date"]))
        self.assertEqual(data["tasks"][0]["priority"], "urgent")

    def test_first_single_item_for_r21_event_without_case_uses_the_pre_save_version(self):
        EventRemediation.objects.get().delete()
        res = self.post("/report/plan-item-task", {**self.single, "create_jira": False})
        self.assertEqual(res["detail"]["version"], 1)
        self.assertEqual(res["detail"]["report_data"]["short_plan_items"][0]["task_id"], res["task"]["id"])
        self.assertEqual(RemediationTask.objects.count(), 1)
        self.post("/report/plan-item-task", {**self.single, "create_jira": False}, 409)

    def test_stale_indices_cannot_replace_another_saved_plan_or_attach_twice(self):
        plan = self.save_plan()
        wrong = {**self.single, "version": plan["version"], "item": {**self.item, "title": "第二条"}}
        self.post("/report/plan-item-task", wrong, 409)
        self.post("/report/plan-item-task", {**wrong, "index": 5}, 409)
        item = {**self.item, "plan": "short", "plan_index": 0, "create_jira": False}
        self.post("/report/batch-tasks", {"version": plan["version"], "tasks": [item, item]}, 409)
        self.assertFalse(RemediationTask.objects.exists())

    def test_missing_direct_config_preserves_todo_without_queuing_or_false_success(self):
        with patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG="", OPS_JIRA_CONFIG=""):
            self.assertFalse(self.client.get(self.base + "/remediation").json()["jira_create_configured"])
            result = self.post("/report/plan-item-task", self.single)
            self.assertFalse(result["jira_queued"])
            self.assertTrue(result["jira_skipped_reason"])
            self.assertFalse(result["jira_create_configured"])
            self.assertEqual(RemediationTask.objects.count(), 1)
            self.assertFalse(RemediationJira.objects.exists())

    def test_manual_binding_only_uses_configured_gateway_readback(self):
        from .jira import refresh_gateway_statuses, refresh_statuses
        self.post("/report/plan-item-task", {**self.single, "item": {**self.item, "jira_key": "TEST-28"}})
        fields = {"jira_status": "演练完成", "jira_assignee_name": "演练", "jira_assignee_account": "sample"}
        with patch("ops.jira.Client", side_effect=AssertionError("不可用直连回查网关单")):
            refresh_statuses()
        with patch("ops.jira.issue_status", return_value=fields) as query:
            refresh_gateway_statuses()
            query.assert_called_once_with("TEST-28")
        self.assertEqual(RemediationJira.objects.get().jira_status, "演练完成")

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

    def test_event_gateway_requires_system_and_honors_user_override(self):
        task = self.manual_task()
        path = f"/remediation/tasks/{task['id']}/jira"
        options = {**self.options, "start_date": self.item["start_date"]}
        options.pop("category", None)
        self.post(path, {"version": task["version"], "options": options}, 400)
        self.assertFalse(RemediationJira.objects.exists())
        self.collect(system="支付中心")
        self.post(path, {"version": task["version"], "options": options}, 400)
        self.collect(system="PAY_CORE")
        self.post(path, {"version": task["version"], "options": {**options, "project_key": " "}}, 400)
        self.assertFalse(RemediationJira.objects.exists())
        self.post(path, {"version": task["version"], "options": options}, 202)
        default_job = RemediationJira.objects.get()
        self.assertEqual((default_job.jira_gateway, default_job.state, default_job.payload["project_key"], default_job.payload["category"]),
                         (True, "queued", "PAY_CORE", "脚本开发"))
        task2 = self.manual_task()
        path2 = f"/remediation/tasks/{task2['id']}/jira"
        request = {"version": task2["version"], "options": {**self.options, "start_date": self.item["start_date"], "project_key": " ledger "}}
        self.post(path2, request, 202)
        self.post(path2, request, 202)
        job = RemediationJira.objects.get(task_id=task2["id"])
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
        bad_data = {**self.single, "jira_options": {**self.options, "project_key": "BAD-ID"}}
        before = EventRemediation.objects.get()
        self.post(path, bad_data, 400)
        self.assertFalse(RemediationTask.objects.exists())
        self.assertFalse(RemediationJira.objects.exists())
        after = EventRemediation.objects.get()
        self.assertEqual((after.version, after.report_data), (before.version, before.report_data))
        data = {**self.single, "jira_options": {**self.options}}
        self.post(path, data, 400)
        self.assertFalse(RemediationTask.objects.exists())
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

    @with_local_jira
    def test_direct_adapter_still_queues_without_system_or_gateway_options(self):
        with patch.dict("os.environ", OPS_JIRA_CREATE_CONFIG=""):
            missing = {k: v for k, v in self.single.items() if k != "version"}
            self.post("/report/plan-item-task", missing, 400)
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

    def test_event_gateway_rejects_non_string_project_key_or_category(self):
        task = self.manual_task()
        path = f"/remediation/tasks/{task['id']}/jira"
        self.post(path, {"version": task["version"], "options": {"project_key": 123, "start_date": self.item["start_date"]}}, 400)
        self.post(path, {"version": task["version"], "options": {"category": ["脚本开发"], "project_key": "PAY", "start_date": self.item["start_date"]}}, 400)
        self.assertFalse(RemediationJira.objects.exists())
