from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import Mock, patch

from django.db import connection, connections, transaction
from django.test import Client as HttpClient, TestCase, TransactionTestCase
from django.utils import timezone

from .incident_collector import store_incident
from .jira import refresh_gateway_statuses
from .jira_client import JiraError
from .jira_create_api import SUPPORT_CATEGORIES
from .test_jira_fixture import with_local_jira
from .models import Audit, Incident, Meeting, Person, Project, ProjectEvent, ProjectGroup, RemediationJira, RemediationTask
from .remediation import meeting_events
from .remediation_jira import next_remediation_job


class RemediationJiraTests(TestCase):
    def setUp(self):
        self.sre = Person.objects.create(username="sam", role="sre")
        self.member = Person.objects.create(username="lee", role="member")
        self.outsider = Person.objects.create(username="other", role="member")
        self.client.force_login(self.sre)
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind":"events"})
        self.projects = [Project.objects.create(name=name, reporter=self.sre, group=group, event_system_ids=["PAY"])
                         for name in ("一季度整改", "专项复盘")]
        for p in self.projects:
            p.followers.add(self.member)
        store_incident("PAY", [p.pk for p in self.projects], "FAULT-5", {"reason": "支付延迟"})
        self.bases = [f"/api/projects/{p.pk}/events/{p.events.get().pk}/remediation" for p in self.projects]
        self.url = self.bases[0] + "/tasks"
        payload = {"plan": "short", "title": "确认切换", "assignee": self.member.username, "due_date": "2026-12-20"}
        self.task = self.post(self.url, payload, 201)
        self.item = self.url + f"/{self.task['id']}"
        self.build = self.item + "/jira"
        self.fields = {"version": 1, "options": {"project_key": "PAY", "category": SUPPORT_CATEGORIES[0],
                       "start_date": "2026-12-12", "assignee": "lee", "estimate_hours": "4"}}

    def post(self, url, data, status):
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:300])
        return response.json()

    def test_shared_retry_locks_both_projects_before_incident(self):
        original, other = self.projects
        job = RemediationJira.objects.create(
            task_id=self.task["id"], state="failed", jira_gateway=True,
            payload={"project_id": original.pk, "jira_assignee": self.member.username},
        )
        locked = []

        def record_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql:
                for model in (Project, Incident):
                    if connection.ops.quote_name(model._meta.db_table) in sql:
                        if model is Project and {original.pk, other.pk} <= set(params):
                            self.assertNotIn(" JOIN ", sql)
                            self.assertNotIn("deleted_at", sql)
                        locked.append((model, params))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record_lock):
            self.post(self.bases[1] + f"/tasks/{job.task_id}/jira", {"retry": True}, 202)
        incident = next(i for i, (model, _) in enumerate(locked) if model is Incident)
        self.assertTrue(any(model is Project and {original.pk, other.pk} <= set(params)
                            for model, params in locked[:incident]))
        self.assertNotIn(Project, [model for model, _ in locked[incident:]])
        job.refresh_from_db()
        self.assertEqual(job.state, "queued")

    def test_meeting_shows_shared_issue_status_without_ticket_payload_or_account(self):
        warning = "Jira 状态查询失败，请稍后刷新查看"
        job = RemediationJira.objects.create(task_id=self.task["id"], state="synced", jira_key="PAY-42",
            jira_gateway=True, jira_status="待变更评审", detail=warning, jira_assignee_account="not-for-screen",
            payload={"description": "private"})
        today = timezone.localdate()
        ids = [p.pk for p in self.projects]
        for detail in (warning, ""):
            rows = meeting_events(ids, today, today)
            for project_id in ids:
                task = rows[project_id][0]["tasks"][0]
                self.assertEqual((task["jira_key"], task["jira_status"], task["sync_state"], task["sync_error"]),
                                 ("PAY-42", "待变更评审", "synced", detail))
                self.assertFalse(task["done"])
                self.assertFalse({"payload", "jira_assignee_account", "can_create_jira"} & task.keys())
            job.detail = ""
            job.save(update_fields=["detail"])

    @with_local_jira
    @patch("ops.remediation_jira.gateway_enabled", return_value=False)
    def test_sdk_custom_description_accepts_no_gateway_options(self, gateway):
        for opts in ({"project_key": "PAY"}, {"description": "x" * 10001}, {"description": None}):
            self.post(self.build, {"version": 1, "options": opts}, 400)
        self.post(self.build, {"version": 1, "options": {"description": "  复核说明  "}}, 202)
        self.assertEqual(RemediationJira.objects.get().payload["description"], "复核说明")

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_link_recorded_before_first_query_and_survives_interruption(self, gateway, configured):
        self.post(self.build, self.fields, 202)
        with (patch("ops.remediation_jira.create_issue", return_value="PAY-42") as create,
              patch("ops.jira_create_api._config", return_value={"query_url": "mock-query"}),
              patch("ops.jira_create_api._post", side_effect=InterruptedError("worker exit"))):
            with self.assertRaises(InterruptedError):
                next_remediation_job()
            job = RemediationJira.objects.get()
            self.assertEqual((job.state, job.jira_key, job.jira_status), ("synced", "PAY-42", ""))
            self.assertFalse(next_remediation_job())
            create.assert_called_once()
        with patch("ops.jira.issue_status", return_value={"jira_status": "已恢复"}) as query:
            refresh_gateway_statuses()
            query.assert_called_once_with("PAY-42")
        job.refresh_from_db()
        self.assertEqual(job.jira_status, "已恢复")

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_host_create_only_on_real_agenda_link_of_shared_task(self, gateway, configured):
        first, second = self.projects
        meeting = Meeting.objects.create(host=self.outsider, kind="week", title="复盘", status="live",
            start_date="2026-12-10", end_date="2026-12-11", agenda=[{"project_id": second.pk, "minutes": 10}])
        self.client.force_login(self.outsider)
        body = {**self.fields, "meeting_id": meeting.pk}
        build = self.bases[1] + f"/tasks/{self.task['id']}/jira"
        self.post(build, self.fields, 403)
        self.post(self.build, body, 400)
        self.post(build.replace(f"/events/{second.events.get().pk}/", f"/events/{first.events.get().pk}/"), body, 404)
        self.post(build.replace(f"/tasks/{self.task['id']}/", "/tasks/999999/"), body, 404)
        self.post(self.bases[1] + "/tasks", {"title": "不能新增", "plan": "short", "assignee": "lee"}, 403)
        self.post(build, {**body, "meeting_id": 999999}, 404)
        second.followers.remove(self.member)
        self.post(build, body, 400)
        second.followers.add(self.member)
        for status, voided, expected in (("locked", None, 403), ("ended", None, 409), ("live", timezone.now(), 404)):
            Meeting.objects.filter(pk=meeting.pk).update(status=status, voided_at=voided)
            self.post(build, body, expected)
        Meeting.objects.filter(pk=meeting.pk).update(status="live", voided_at=None)
        self.assertFalse(RemediationJira.objects.exists())
        self.assertEqual(self.post(build, body, 202)["state"], "queued")
        self.post(build, body, 202)
        job = RemediationJira.objects.get()
        self.assertEqual((job.payload["project_id"], job.payload["reporter"]), (second.pk, self.outsider.username))
        entry = Audit.objects.get(action="jira_submit")
        self.assertEqual(entry.after, {"project_id": second.pk, "meeting_id": meeting.pk})
        job.state = "failed"
        job.save()
        self.post(build, {"retry": True, "meeting_id": meeting.pk}, 403)
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")
        self.client.force_login(self.member)
        self.assertEqual(self.post(self.build, {"retry": True}, 202)["state"], "queued")

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_shared_gateway_queue_permissions_and_completion(self, gateway, configured):
        self.client.force_login(self.outsider)
        self.post(self.build, self.fields, 403)
        self.client.force_login(self.member)
        self.post(self.build, {**self.fields, "version": 4}, 409)
        self.post(self.build, {**self.fields, "options": {**self.fields["options"], "assignee": "other"}}, 400)
        self.assertFalse(RemediationJira.objects.exists())
        self.post(self.build, self.fields, 202)
        other_build = self.bases[1] + f"/tasks/{self.task['id']}/jira"
        self.post(other_build, self.fields, 202)
        job = RemediationJira.objects.get()
        self.assertEqual([job.payload[k] for k in ("title", "project_key", "start_date", "end_date", "original_estimate")],
                         ["确认切换", "PAY", "2026-12-12", "2026-12-20", "4h"])
        with patch("ops.jira_create_api._config", return_value={"url":"mock-create", "query_url":"mock-query"}), \
             patch("ops.jira_create_api._post", side_effect=[{"key": "PAY-42"}, {
                 "工单号": "PAY-42", "状态": "待处理", "经办人": "示例经办人"}]) as send:
            self.assertTrue(next_remediation_job())
            self.assertFalse(next_remediation_job())
            self.assertEqual(send.call_args_list[0].args[2], job.link_label.hex)
            self.assertEqual(send.call_args_list[0].args[1]["reporter"], "lee")
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args_list[1].args, ("mock-query", {"issue_key": "PAY-42", "format": "yes"}))
        self.assertEqual(self.post(other_build, self.fields, 202)["state"], "linked")
        for base in self.bases:
            row = self.client.get(base).json()["tasks"][0]
            self.assertEqual([row[k] for k in ("jira_key", "sync_state", "jira_status")], ["PAY-42", "synced", "待处理"])
            self.assertEqual((row["jira_assignee_account"], row["jira_assignee_name"]), ("", "示例经办人"))
        self.client.force_login(self.sre)
        self.assertEqual(self.client.delete(self.item, {"version":1}, content_type="application/json").status_code, 409)

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_gateway_readback_warning_and_status_recovery_across_shared_tasks(self, gateway, configured):
        self.post(self.build, self.fields, 202)
        warning = "Jira 状态查询失败，请稍后刷新查看"
        replies = [
            {"key": "PAY-42"},
            JiraError("内部错误样例", reason="transport"),
            {"工单号": "PAY-42", "状态": "等待复核 / Review", "经办人": "sam"},
            {"工单号": "PAY-99", "状态": "其他工单", "经办人": None},
            {"工单号": "PAY-42", "状态": "已关闭"},
        ]
        with (patch("ops.jira_create_api._config", return_value={"url": "mock-create", "query_url": "mock-query"}),
              patch("ops.jira_create_api._post", side_effect=replies) as send):
            self.assertTrue(next_remediation_job())
            job = RemediationJira.objects.get()
            self.assertEqual((job.jira_key, job.state, job.jira_status, job.detail), ("PAY-42", "synced", "", warning))
            self.assertEqual(self.post(self.build, {"retry": True}, 202)["state"], "linked")
            self.assertFalse(next_remediation_job())
            job.jira_assignee_account = "sam"
            job.save(update_fields=["jira_assignee_account"])
            for status, display, detail in (
                ("等待复核 / Review", "sam", ""),
                ("等待复核 / Review", "sam", warning),
                ("已关闭", "", ""),
            ):
                refresh_gateway_statuses()
                job.refresh_from_db()
                self.assertEqual((job.jira_status, job.jira_assignee_account, job.jira_assignee_name, job.detail),
                                 (status, "", display, detail))
                for base in self.bases:
                    row = self.client.get(base).json()["tasks"][0]
                    self.assertEqual((row["jira_key"], row["sync_state"], row["jira_status"], row["sync_error"]),
                                     ("PAY-42", "synced", status, detail))
                    self.assertEqual((row["done"], row["assignee"]), (False, "lee"))
            self.assertEqual([call.args[0] for call in send.call_args_list], ["mock-create"] + ["mock-query"] * 4)
            self.assertEqual([call.args[1] for call in send.call_args_list[1:]],
                             [{"issue_key": "PAY-42", "format": "yes"}] * 4)

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_retries_preserve_key_and_ambiguous_post_cannot_resend(self, gateway, configured):
        self.post(self.build, self.fields, 202)
        with patch("ops.remediation_jira.create_issue", side_effect=JiraError("无法创建")) as send:
            self.assertTrue(next_remediation_job())
            first = send.call_args.kwargs["request_id"]
        self.post(self.build, {"retry":True}, 202)
        with patch("ops.remediation_jira.create_issue", side_effect=JiraError("结果未知", True)) as send:
            self.assertTrue(next_remediation_job())
            self.assertEqual(send.call_args.kwargs["request_id"], first)
        self.assertEqual(self.post(self.build, {"retry":True}, 202)["state"], "failed")
        self.assertFalse(next_remediation_job())
        self.assertEqual(RemediationJira.objects.get().state, "uncertain")

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_stale_worker_verifies_without_second_gateway_post(self, gateway, configured):
        self.post(self.build, self.fields, 202)
        RemediationJira.objects.update(state="running", updated_at=timezone.now()-timedelta(hours=1))
        with patch("ops.jira_create_api._post") as send:
            self.assertTrue(next_remediation_job())
            send.assert_not_called()
        self.assertEqual(RemediationJira.objects.get().state, "uncertain")

    @patch("ops.remediation_jira.create_url_configured", return_value=True)
    @patch("ops.remediation_jira.gateway_enabled", return_value=True)
    def test_missing_due_date_saved_and_pending_job_blocks_source_project_deletion(self, gateway, configured):
        task = self.post(self.url, {"plan":"long", "title":"补齐日期", "assignee":"lee"}, 201)
        data = {**self.fields, "options": {**self.fields["options"], "end_date":"2026-12-30"}}
        self.post(self.url+f"/{task['id']}/jira", data, 202)
        row = next(t for t in self.client.get(self.bases[0]).json()["tasks"] if t["id"] == task["id"])
        self.assertEqual((row["due_date"],row["version"]), ("2026-12-30",2))
        self.client.force_login(Person.objects.create(username="admin", role="admin"))
        project = self.projects[0]
        resp = self.client.delete(f"/api/projects/{project.pk}", {"version":project.version},
                                  content_type="application/json")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("Jira",resp.json()["error"])

    @with_local_jira
    @patch("ops.remediation_jira.gateway_enabled", return_value=False)
    def test_private_event_sdk_and_deletion_guard(self, gateway):
        project = self.projects[0]
        event = ProjectEvent.objects.create(title="手工故障", project=project, recorder=self.sre)
        base = f"/api/projects/{project.pk}/events/{event.pk}"
        url = base+"/remediation/tasks"
        task = self.post(url, {"plan":"long", "title":"验证容灾", "assignee":"lee"}, 201)
        self.post(url+f"/{self.task['id']}/jira", {"version":1}, 404)
        self.post(url+f"/{task['id']}/jira", {"version":1}, 202)
        self.assertEqual(self.client.delete(base, {"version":1}, content_type="application/json").status_code, 409)
        client = Mock()
        client.config = {}
        client.find.return_value = None
        client.create.return_value = "MOCK-3"
        client.read.return_value = {"summary":"验证容灾", "description":"手工故障", "status":{"name":"Open"}}
        self.assertTrue(next_remediation_job(lambda:client))
        self.assertEqual(RemediationJira.objects.get().jira_key, "MOCK-3")
        client.create.assert_called_once()


class ConcurrentRemediationJiraTests(TransactionTestCase):
    def test_shared_retry_rechecks_project_after_concurrent_group_switch(self):
        owner = Person.objects.create(username="owner", role="sre")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        original, other = [Project.objects.create(name=n, group=group, reporter=owner, event_system_ids=["D"])
                           for n in ("原建单项目", "重试入口")]
        store_incident("D", [original.pk, other.pk], "D-8", {"reason": "共享事件"})
        event = other.events.get()
        task = RemediationTask.objects.create(remediation=event.incident.remediation, title="核对", assignee=owner)
        job = RemediationJira.objects.create(task=task, state="failed", jira_gateway=True,
                                             payload={"project_id": original.pk, "jira_assignee": owner.username})
        self.client.force_login(owner)
        url = f"/api/projects/{other.pk}/events/{event.pk}/remediation/tasks/{task.pk}/jira"
        waiting = Event()

        def signal_prelock(execute, sql, params, many, context):
            if ("FOR UPDATE" in sql and connection.ops.quote_name(Project._meta.db_table) in sql
                    and {original.pk, other.pk} <= set(params)):
                waiting.set()
            return execute(sql, params, many, context)

        def retry():
            try:
                client = HttpClient()
                client.cookies = self.client.cookies.copy()
                with connection.execute_wrapper(signal_prelock):
                    return client.post(url, {"retry": True}, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            for version, group_id, status, state in ((1, None, 404, "failed"), (2, group.pk, 202, "queued")):
                waiting.clear()
                with transaction.atomic():
                    response = self.client.patch(f"/api/projects/{other.pk}", {"group_id": group_id, "version": version},
                                                 content_type="application/json")
                    self.assertEqual(response.status_code, 200, response.content)
                    result = pool.submit(retry)
                    self.assertTrue(waiting.wait(timeout=10))
                self.assertEqual(result.result(timeout=10), status)
                job.refresh_from_db()
                self.assertEqual((job.state, job.payload["project_id"]), (state, original.pk))

    def test_switch_rechecks_last_shared_link_after_waiting_for_incident(self):
        self._switch_after_link_removal(delete=False)

    def test_switch_rechecks_shared_link_after_concurrent_soft_delete(self):
        self._switch_after_link_removal(delete=True)

    def _switch_after_link_removal(self, *, delete):
        owner = Person.objects.create(username="owner", role="sre")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        first, second = [Project.objects.create(name=n, group=group, reporter=owner, event_system_ids=["D"])
                         for n in ("共享一", "共享二")]
        store_incident("D", [first.pk, second.pk], "D-7", {"reason": "同一故障"})
        incident = first.events.get().incident
        RemediationTask.objects.create(remediation=incident.remediation, title="尚未整改", assignee=owner)
        self.client.force_login(owner)
        if delete:
            admin = HttpClient()
            admin.force_login(Person.objects.create(username="admin", role="admin"))
        waiting = Event()

        def signal_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and connection.ops.quote_name(Incident._meta.db_table) in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def switch(client, project):
            return client.patch(f"/api/projects/{project.pk}", {"version": 1, "group_id": None},
                                content_type="application/json").status_code

        def switch_second():
            try:
                client = HttpClient()
                client.cookies = self.client.cookies.copy()
                with connection.execute_wrapper(signal_lock):
                    return switch(client, second)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                Project.objects.select_for_update().get(pk=first.pk)
                Incident.objects.select_for_update().get(pk=incident.pk)
                result = pool.submit(switch_second)
                self.assertTrue(waiting.wait(timeout=10))
                if delete:
                    response = admin.delete(f"/api/projects/{first.pk}", {"version": 1},
                                            content_type="application/json")
                    self.assertEqual(response.status_code, 204)
                else:
                    self.assertEqual(switch(self.client, first), 200)
            self.assertEqual(result.result(timeout=10), 409)
        second.refresh_from_db()
        self.assertEqual(second.group_id, group.pk)

    @with_local_jira
    def test_two_project_links_submit_the_same_task(self):
        owner = Person.objects.create(username="owner", role="sre")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind":"events"})
        projects = [Project.objects.create(name=n, group=group, reporter=owner, event_system_ids=["D"])
                    for n in ("共享一", "共享二")]
        store_incident("D", [p.pk for p in projects], "D-5", {"reason":"同一故障"})
        paths = [f"/api/projects/{p.pk}/events/{p.events.get().pk}/remediation/tasks" for p in projects]
        self.client.force_login(owner)
        resp = self.client.post(paths[0], {"title":"恢复任务", "plan":"short", "assignee":"owner"},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 201, resp.content)
        task_id = resp.json()["id"]
        barrier = Barrier(2)

        def submit(url):
            try:
                client = HttpClient()
                client.cookies = self.client.cookies.copy()
                barrier.wait(timeout=10)
                result = client.post(url + f"/{task_id}/jira", {"version":1}, content_type="application/json")
                return result.status_code, result.json()["state"]
            finally:
                connections.close_all()

        with patch("ops.remediation_jira.gateway_enabled", return_value=False), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(submit, paths)), [(202, "queued"), (202, "queued")])
        self.assertEqual(RemediationJira.objects.filter(task_id=task_id).count(), 1)

    @with_local_jira
    def test_delete_sees_a_submission_committed_after_its_read_snapshot(self):
        owner = Person.objects.create(username="owner", role="sre")
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        projects = [Project.objects.create(name=name, group=group, reporter=owner, event_system_ids=["D"])
                    for name in ("共享甲", "共享乙")]
        store_incident("D", [p.pk for p in projects], "D-6", {"reason": "共享故障"})
        paths = [f"/api/projects/{p.pk}/events/{p.events.get().pk}/remediation/tasks" for p in projects]
        self.client.force_login(owner)
        response = self.client.post(paths[0], {"title": "核对工单", "plan": "short", "assignee": "owner"},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 201)
        task_id = response.json()["id"]

        def submit():
            try:
                client = HttpClient()
                client.cookies = self.client.cookies.copy()
                return client.post(f"{paths[1]}/{task_id}/jira", {"version": 1},
                                   content_type="application/json").status_code
            finally:
                connections.close_all()

        with patch("ops.remediation_jira.gateway_enabled", return_value=False), ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                self.assertFalse(RemediationJira.objects.filter(task_id=task_id).exists())
                self.assertEqual(pool.submit(submit).result(timeout=10), 202)
                response = self.client.delete(f"{paths[0]}/{task_id}", {"version": 1},
                                              content_type="application/json")
                self.assertEqual(response.status_code, 409)
        self.assertTrue(RemediationTask.objects.filter(pk=task_id).exists())
        self.assertEqual(RemediationJira.objects.get(task_id=task_id).state, "queued")
