"""Exercise the production protocol against a disposable loopback HTTP gateway."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread, local
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from .jira import gateway_lookup, next_job, refresh_gateway_statuses, refresh_statuses
from .jira_create_api import CONFIG_ENV, READBACK_FAILED
from .jira_permissions import can_manage_jira
from .models import (
    Audit, EventRemediation, JiraJob, Milestone, Person, Project, ProjectEvent,
    ProjectGroup, RemediationJira, RemediationTask, Todo,
)
from .remediation_jira import next_remediation_job
from .system_catalog import jira_systems


class GatewayTests(TestCase):
    def setUp(self):
        self.requests = []
        self.created = {
            "retCode": 200,
            "retData": {"key": "YWFW-31", "id": "900", "self": "unused"},
        }
        self.queried = {
            "code": "0000",
            "data": {"工单号": "YWFW-31", "状态": "已关闭", "经办人": "示例经办人", "标题": "工单示例"},
        }
        scenario = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                scenario.requests.append((self.path, body, self.headers))
                reply = {
                    "/jira/create": scenario.created,
                    "/jira/get_issue": scenario.queried,
                    "/jira/systems": getattr(scenario, "catalog", []),
                }[self.path]
                if callable(reply):
                    reply = reply(body["page"])
                if reply is None:  # Upstream received the POST, then lost the response.
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(reply).encode())

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        cfg = Path(self.enterContext(TemporaryDirectory())) / "gateway.json"
        root = f"http://127.0.0.1:{server.server_port}/jira"
        cfg.write_text(
            json.dumps(
                {
                    "url": root + "/create",
                    "query_url": root + "/get_issue",
                    "assigneeAccounts": {"other": "jira-other", "lead": "jira-lead"},
                }
            )
        )
        self.enterContext(patch.dict(os.environ, {CONFIG_ENV: str(cfg)}))
        self.lead = Person.objects.create_user("lead", role="sre")
        self.owner = Person.objects.create_user("owner")
        self.other = Person.objects.create_user("other")
        self.project = Project.objects.create(name="一组", reporter=self.lead)
        self.project.followers.add(self.owner, self.other)
        self.ms = Milestone.objects.create(project=self.project, title="里程碑")
        self.t = self.todo("待办甲")
        self.client.force_login(self.lead)

    def todo(self, title):
        return Todo.objects.create(
            milestone=self.ms,
            assignee=self.owner,
            title=title,
            description="联调说明",
            start_date="2026-12-02",
            end_date="2026-12-03",
        )

    def submit(self, ids=None, options=None, action="submit"):
        ids = ids or [self.t.pk]
        rows = {
            str(i): {"category": "脚本开发", **(options or {}).get(str(i), {})}
            for i in ids
        }
        response = self.client.post(
            "/api/jira/" + action,
            {"todo_ids": ids, "options": rows},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        return response.json()

    def test_searchable_system_directory_contract(self):
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": ""}):
            self.assertEqual(self.client.get("/api/jira/systems").json(), {"configured": False, "systems": []})
        config = json.loads(Path(os.environ[CONFIG_ENV]).read_text())
        url = config["url"].rsplit("/", 1)[0] + "/systems"
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            self.catalog = {"unexpected": []}
            self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
            item = {"systemId": "ARMS", "systemName": "资产管理"}
            self.catalog = {"code": "0000", "data": [item, item]}
            for _ in range(2):
                self.assertEqual(self.client.get("/api/jira/systems").json(), {"configured": True, "systems": [item]})
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(self.requests[-1][1], {"configData": "system_list", "page": 1, "pageSize": 500,
                             "filter": "system_production_status = 投产", "fields": ["systemId", "systemName"]})

    def test_system_directory_loads_all_pages_before_caching(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        first = [{"systemId": f"SYS{i:04}", "systemName": f"系统{i}"} for i in range(500)]
        last = {"systemId": "Z_LAST", "systemName": "末页系统"}
        # Count raw rows for pagination, even when a page contains duplicates.
        self.catalog = lambda page: {"code": "0000", "data": {
            1: first[:499] + [first[0]],
            2: [{"systemId": " sys0000 ", "systemName": "重复项"}, first[-1], last],
        }[page]}
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            for _ in range(2):
                result = self.client.get("/api/jira/systems")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json(), {"configured": True, "systems": first + [last]})
        self.assertEqual([body for _, body, _ in self.requests], [
            {"configData": "system_list", "filter": "system_production_status = 投产",
             "fields": ["systemId", "systemName"], "page": page, "pageSize": 500}
            for page in (1, 2)
        ])

    def test_system_directory_full_page_needs_valid_end_before_caching(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        rows = [{"systemId": f"SYS{i:04}", "systemName": f"系统{i}"} for i in range(500)]
        first = {"code": "0000", "data": rows}
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            for label, second in (
                ("error", {"code": "0001", "data": rows[:1]}),
                ("non-array", {"code": "0000", "data": None}),
                ("invalid rows", {"code": "0000", "data": [None]}),
                ("protocol change", []), ("repeat", first), ("disconnect", None),
            ):
                with self.subTest(second=label):
                    self.catalog = lambda page: first if page == 1 else second
                    self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
                    self.assertEqual([body["page"] for _, body, _ in self.requests[-2:]], [1, 2])
            self.catalog = lambda page: first if page == 1 else {"code": "0000", "data": []}
            self.assertEqual(self.client.get("/api/jira/systems").json()["systems"], rows)
            self.assertEqual([body["page"] for _, body, _ in self.requests[-2:]], [1, 2])

    def test_system_directory_uses_one_timeout_budget_across_pages(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        item = {"systemId": "TEST", "systemName": "示例"}
        self.catalog = {"code": "0000", "data": [item] * 500}
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            with patch("ops.system_catalog.monotonic", side_effect=[0, 0, 7, 9]):
                self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
            self.assertEqual(len(self.requests), 1)
            self.catalog = {"code": "0000", "data": [item]}
            self.assertEqual(self.client.get("/api/jira/systems").json()["systems"], [item])
            self.assertEqual([body["page"] for _, body, _ in self.requests], [1, 1])

    def test_system_directory_requires_success_code_and_array(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        rows = [{"systemId": "TEST", "systemName": "示例"}]
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            for reply in ({"code": 0, "data": rows}, {"code": "0001", "data": rows}, {"data": rows},
                          {"code": "0000", "data": rows, "retCode": 500},
                          {"code": "0000"}, {"code": "0000", "data": {}}, {"code": "0000", "data": [None]}):
                self.catalog = reply
                self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
            self.catalog = {"code": "0000", "data": []}
            self.assertEqual(self.client.get("/api/jira/systems").json(), {"configured": True, "systems": []})

    def test_system_directory_rejects_bare_arrays_without_caching(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        rows = [{"systemId": "DEMO", "systemName": "示例"}]
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            for reply in ([], rows):
                self.catalog = reply
                self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
            self.catalog = {"code": "0000", "data": rows}
            self.assertEqual(self.client.get("/api/jira/systems").json()["systems"], rows)
        self.assertEqual(len(self.requests), 3)

    def test_system_directory_rejects_malformed_urls_before_request(self):
        for url in ("http://@example.invalid/", "https://example.invalid/#part", "http://example.invalid:0/"):
            with self.subTest(url=url), patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}), \
                    patch("ops.system_catalog.build_opener", side_effect=OSError) as opener:
                self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
                opener.assert_not_called()

    def test_system_directory_coalesces_simultaneous_cache_misses(self):
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        self.catalog = {"code": "0000", "data": [{"systemId": "OPS", "systemName": "演练"}]}
        misses, thread = Barrier(2), local()

        def read(key):
            if not getattr(thread, "started", False):
                thread.started = True
                misses.wait(timeout=3)
                return None
            return cache.get(key)

        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}), \
                patch("ops.system_catalog.cache", wraps=cache) as cached, ThreadPoolExecutor(max_workers=2) as pool:
            cached.get.side_effect = read
            results = list(pool.map(lambda _: jira_systems.__wrapped__(None, {}), range(2)))
        self.assertEqual(results, [{"configured": True, "systems": self.catalog["data"]}] * 2)
        self.assertEqual(len(self.requests), 1)

    def test_system_directory_preserves_usable_entries_and_normalizes_project_keys(self):
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": "invalid://catalog"}):
            self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
        self.assertFalse(self.requests)
        url = json.loads(Path(os.environ[CONFIG_ENV]).read_text())["url"].rsplit("/", 1)[0] + "/systems"
        with patch.dict(os.environ, {"OPS_CMDB_SYSTEM_URL": url}):
            rows = [
                None, {"systemId": "EMPTY", "systemName": None},
                {"systemId": "BAD-1", "systemName": "异常"},
                {"systemId": "X" * 99, "systemName": "过长"},
            ]
            self.catalog = {"code": "0000", "data": rows}
            self.assertEqual(self.client.get("/api/jira/systems").status_code, 502)
            rows.append({"systemId": " ok_1 ", "systemName": " 可选系统 "})
            self.assertEqual(self.client.get("/api/jira/systems").json()["systems"],
                             [{"systemId": "OK_1", "systemName": "可选系统"}])

    def run_job(self):
        self.assertTrue(next_job(lambda: self.fail("生产工单调用了本机 Jira 客户端")))
        self.t.refresh_from_db()

    def test_creation_and_status_are_independent_of_local_task(self):
        opts = {
            str(self.t.pk): {
                "assignee": "other",
                "estimate_hours": "3.5",
                "reporter": "other",
            }
        }
        self.assertEqual(self.submit(options=opts)[0]["state"], "queued")
        self.assertEqual(self.submit()[0]["state"], "pending")
        self.run_job()
        self.assertEqual(
            [r[0] for r in self.requests], ["/jira/create", "/jira/get_issue"]
        )
        self.assertEqual(
            self.requests[0][1],
            {
                "systemId": "YWFW",
                "issue_type": "运维支持-脚本开发",
                "summary": "待办甲",
                "description": "联调说明",
                "original_estimate": "3.5h",
                "start_date": "2026-12-02",
                "end_date": "2026-12-03",
                "assignee": "jira-other",
                "reporter": "jira-lead",
            },
        )
        self.assertEqual(self.requests[0][2]["Content-Type"], "application/json")
        self.assertEqual(self.requests[0][2]["X-Request-ID"], self.t.link_label.hex)
        self.assertEqual(self.requests[1][1], {"issue_key": "YWFW-31", "format": "yes"})
        self.assertEqual(
            (self.t.jira_key, self.t.jira_status, self.t.status, self.t.assignee_id),
            ("YWFW-31", "已关闭", "open", self.owner.pk),
        )
        self.assertEqual((self.t.jira_assignee_account, self.t.jira_assignee_name), ("", "示例经办人"))
        self.assertEqual(self.t.title, "待办甲")
        self.assertEqual(self.submit()[0]["state"], "linked")
        local = Mock()
        refresh_statuses(local)
        local.read.assert_not_called()
        self.queried["data"].update({"经办人": None, "状态": "处理中"})
        refresh_gateway_statuses()
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[-1][:2], ("/jira/get_issue", {"issue_key": "YWFW-31", "format": "yes"}))
        self.t.refresh_from_db()
        self.assertEqual(
            (
                self.t.jira_status,
                self.t.jira_assignee_account,
                self.t.jira_assignee_name,
            ),
            ("处理中", "", ""),
        )
        self.client.force_login(self.owner)
        uri = f"/api/todos/{self.t.pk}"
        response = self.client.patch(
            uri, {"version": 1, "status": "done"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["jira_status"], "处理中")
        self.assertEqual(
            self.client.delete(
                uri, {"version": 2}, content_type="application/json"
            ).status_code,
            403,
        )
        self.client.force_login(self.lead)
        self.assertEqual(self.client.delete(uri, {"version": 2}, content_type="application/json").status_code, 409)
        self.assertEqual(JiraJob.objects.count(), 1)

    def test_batch_defaults_and_project_membership(self):
        invalid = self.todo("待办乙")
        stranger = Person.objects.create_user("outside")
        second = Project.objects.create(name="二组", reporter=stranger)
        second.followers.add(stranger)
        opts = {
            str(invalid.pk): {"assignee": "outside"},
            str(self.t.pk): {"estimate_hours": ""},
        }
        result = self.submit([invalid.pk, self.t.pk], opts)
        self.assertEqual([r["state"] for r in result], ["failed", "queued"])
        self.assertIn("项目", result[0]["error"])
        self.run_job()
        self.assertEqual(self.requests[0][1]["original_estimate"], "2h")
        self.assertEqual(self.requests[0][1]["assignee"], "owner")
        self.assertFalse(JiraJob.objects.filter(todo=invalid).exists())

    def test_sre_batch_create_and_retry_use_current_project_membership_for_each_row(self):
        outside = Project.objects.create(name="另一项目", reporter=self.owner)
        outside.followers.add(self.owner)
        other_ms = Milestone.objects.create(project=outside, title="另一阶段")
        foreign = self.todo("未参与项目")
        foreign.milestone = other_ms
        foreign.save(update_fields=["milestone"])
        ids = [self.t.pk, foreign.pk]
        result = self.submit(ids)
        self.assertEqual([row["state"] for row in result], ["queued", "failed"])
        self.assertFalse(JiraJob.objects.filter(todo=foreign).exists())

        # The project reporter can submit the foreign row as its local assignee.
        self.client.force_login(self.owner)
        self.assertEqual(self.submit([foreign.pk])[0]["state"], "queued")
        JiraJob.objects.filter(todo_id__in=ids).update(state="failed")
        Todo.objects.filter(pk__in=ids).update(sync_state="failed")
        self.project.reporter = self.owner
        self.project.save(update_fields=["reporter"])
        outside.followers.add(self.lead)
        self.client.force_login(self.lead)
        retried = self.submit(ids, action="retry")
        self.assertEqual([row["state"] for row in retried], ["failed", "queued"])
        self.assertEqual(JiraJob.objects.get(todo=self.t).state, "failed")
        self.assertEqual(JiraJob.objects.get(todo=foreign).state, "queued")

    def test_member_can_only_submit_and_retry_own_local_todos(self):
        foreign = self.todo("同项目他人待办")
        foreign.assignee = self.other
        foreign.save(update_fields=["assignee"])
        ids = [self.t.pk, foreign.pk]
        self.client.force_login(self.owner)
        result = self.submit(ids, options={str(foreign.pk): {"assignee": self.owner.username}})
        self.assertEqual([row["state"] for row in result], ["queued", "failed"])
        self.assertFalse(JiraJob.objects.filter(todo=foreign).exists())
        job = JiraJob.objects.get(todo=self.t)
        self.assertEqual(job.payload["reporter"], self.owner.username)
        self.client.force_login(self.other)
        self.assertEqual(self.submit([foreign.pk])[0]["state"], "queued")
        JiraJob.objects.filter(todo_id__in=ids).update(state="failed")
        Todo.objects.filter(pk__in=ids).update(sync_state="failed")
        retried = self.submit(ids, action="retry")
        self.assertEqual([row["state"] for row in retried], ["failed", "queued"])
        self.assertEqual(JiraJob.objects.get(todo=self.t).state, "failed")
        self.assertEqual(JiraJob.objects.get(todo=foreign).state, "queued")

    def test_member_selects_project_assignee_for_own_todo_and_rejects_outside_assignee(self):
        self.client.force_login(self.owner)
        invalid = self.todo("同批待办")
        outsider = Person.objects.create_user("outside")
        result = self.submit([invalid.pk, self.t.pk], options={
            str(invalid.pk): {"assignee": outsider.username},
            str(self.t.pk): {"assignee": self.other.username, "reporter": self.other.username},
        })
        self.assertEqual([(row["todo_id"], row["state"]) for row in result],
                         [(invalid.pk, "failed"), (self.t.pk, "queued")])
        self.assertFalse(JiraJob.objects.filter(todo=invalid).exists())
        self.run_job()
        creates = [body for path, body, _ in self.requests if path == "/jira/create"]
        self.assertEqual([(body["reporter"], body["assignee"]) for body in creates],
                         [(self.owner.username, "jira-other")])
        self.assertEqual(self.t.assignee_id, self.owner.pk)

    def test_local_transfer_does_not_reassign_linked_gateway_issue(self):
        self.queried["data"]["经办人"] = "网关经办人"
        self.assertEqual(self.submit(options={str(self.t.pk): {"assignee": "other"}})[0]["state"], "queued")
        self.run_job()
        self.client.force_login(self.owner)
        response = self.client.patch(f"/api/todos/{self.t.pk}", {"version": 1, "assignee": "lead"},
                                     content_type="application/json")
        self.assertEqual(response.status_code, 400)  # Local todos require a project follower.
        self.project.followers.add(self.lead)
        response = self.client.patch(f"/api/todos/{self.t.pk}", {"version": 1, "assignee": "lead"},
                                     content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.t.refresh_from_db()
        self.assertEqual(self.t.assignee_id, self.lead.pk)
        self.assertEqual((self.t.jira_assignee_account, self.t.jira_assignee_name), ("", "网关经办人"))
        self.assertEqual(list(JiraJob.objects.values_list("action", flat=True)), ["create"])
        self.assertEqual([r[0] for r in self.requests], ["/jira/create", "/jira/get_issue"])

    def test_legacy_sdk_update_payload_preserves_remote_assignee(self):
        original = {"summary": "旧标题", "description": "", "assignee": {"name": "jira-original"}}
        self.t.jira_key = "SDK-31"
        self.t.jira_baseline = original
        self.t.sync_state = "queued"
        self.t.save(update_fields=["jira_key", "jira_baseline", "sync_state"])
        JiraJob.objects.create(todo=self.t, action="update", payload={
            "title": "新标题", "description": "本地内容修改", "assignee": "other", "status": "open",
        })
        remote = {**original, "status": {"name": "Open"}}
        client = Mock()
        client.config = {"assigneeAccounts": {"other": "jira-other"}}
        client.read.return_value = remote
        client.request.side_effect = lambda method, path, payload, expected: remote.update(payload["fields"])

        self.assertTrue(next_job(lambda: client))
        client.request.assert_called_once_with("PUT", "/issue/SDK-31",
                                               {"fields": {"summary": "新标题", "description": "本地内容修改"}}, 204)
        self.t.refresh_from_db()
        self.assertEqual(self.t.sync_state, "synced")
        self.assertEqual(self.t.jira_baseline["assignee"], {"name": "jira-original"})
        self.assertEqual(remote["assignee"], {"name": "jira-original"})
        listed = self.client.get(f"/api/todos/{self.t.pk}").json()
        self.assertEqual(listed["jira_assignee_account"], "jira-original")

    def test_followup_uses_persisted_backend_after_configuration_change(self):
        self.submit()
        with patch.dict(os.environ, {CONFIG_ENV: ""}):
            self.run_job()
            self.assertEqual(self.t.sync_state, "failed")
            self.assertFalse(self.requests)
            self.submit(action="retry")
        self.run_job()
        self.assertEqual(self.t.jira_key, "YWFW-31")
        self.assertEqual(self.requests[0][1]["reporter"], "jira-lead")

    def test_unconfigured_create_url_allows_preview_without_creating_a_job(self):
        Path(os.environ[CONFIG_ENV]).write_text('{"url":"","query_url":""}')
        response = self.client.get("/api/jira/create-options").json()
        self.assertFalse(response["create_url_configured"])
        self.assertIn("脚本开发", response["categories"])
        Todo.objects.filter(pk=self.t.pk).update(end_date=None)
        self.assertIn("待配置", self.submit(options={str(self.t.pk): {"end_date": "2026-12-05"}})[0]["error"])
        self.t.refresh_from_db()
        self.assertIsNone(self.t.end_date)
        self.assertEqual(self.t.version, 1)
        self.assertEqual(self.t.sync_state, "unlinked")
        self.assertFalse(self.t.jira_gateway)
        self.assertFalse(JiraJob.objects.exists())

    def test_fill_only_missing_plan_dates_when_queueing(self):
        self.t.start_date = self.t.end_date = None
        self.t.save()
        supplied = {"start_date": "2026-12-04", "end_date": "2026-12-04"}
        opts = {str(self.t.pk): supplied}
        self.assertEqual(self.submit(options=opts)[0]["state"], "queued")
        self.t.refresh_from_db()
        self.assertEqual(self.t.start_date.isoformat(), supplied["start_date"])
        self.assertEqual(self.t.end_date.isoformat(), supplied["end_date"])
        self.assertEqual(self.t.version, 2)
        change = Audit.objects.get(action="jira_submit", object_id=str(self.t.pk))
        self.assertEqual(change.before, dict.fromkeys(supplied))
        self.assertEqual(change.after, supplied)
        self.assertEqual(self.submit(options=opts)[0]["state"], "pending")
        self.run_job()
        self.assertEqual(self.t.version, 2)
        self.assertEqual(JiraJob.objects.filter(todo=self.t).count(), 1)
        for key, value in supplied.items():
            self.assertEqual(self.requests[0][1][key], value)

    def test_invalid_date_or_stale_choice_preserves_todo_and_queue(self):
        self.t.end_date = None
        self.t.save()
        for options in (
            {"end_date": "2026-12-01"},
            {"end_date": "2026-02-30"},
            {"end_date": "20261204"},
            {"end_date": None},
            {"end_date": ["2026-12-04"]},
            {"start_date": "2026-12-01", "end_date": "2026-12-04"},
            {"end_date": "2026-12-04", "category": "无"},
        ):
            with self.subTest(options=options):
                self.assertEqual(self.submit(options={str(self.t.pk): options})[0]["state"], "failed")
                self.t.refresh_from_db()
                self.assertEqual(self.t.start_date.isoformat(), "2026-12-02")
                self.assertIsNone(self.t.end_date)
                self.assertEqual(self.t.version, 1)
                self.assertFalse(JiraJob.objects.exists())

    def test_batch_fills_dates_only_on_accepted_rows(self):
        other = self.todo("待办乙")
        Todo.objects.filter(pk=self.t.pk).update(start_date=None)
        Todo.objects.filter(pk=other.pk).update(end_date=None)
        result = self.submit([self.t.pk, other.pk], {
            str(self.t.pk): {"start_date": "2026-12-02"},
            str(other.pk): {"end_date": "2026-11-30"},
        })
        self.assertEqual([row["state"] for row in result], ["queued", "failed"])
        self.t.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.t.start_date.isoformat(), "2026-12-02")
        self.assertEqual(self.t.version, 2)
        self.assertIsNone(other.end_date)
        self.assertEqual(other.version, 1)
        self.assertEqual(JiraJob.objects.get().todo_id, self.t.pk)

    def test_invalid_inputs_do_not_queue(self):
        for category in ("", "无", "不存在"):
            self.assertIn(
                "分类",
                self.submit(options={str(self.t.pk): {"category": category}})[0][
                    "error"
                ],
            )
        for hours in ("0", "-1", "abc", "Infinity"):
            result = self.submit(options={str(self.t.pk): {"estimate_hours": hours}})
            self.assertIn("工时", result[0]["error"])
        self.other.is_active = False
        self.other.save()
        self.assertEqual(
            self.submit(options={str(self.t.pk): {"assignee": "other"}})[0]["state"],
            "failed",
        )
        self.t.start_date = None
        self.t.save()
        self.assertIn("开始日", self.submit()[0]["error"])
        self.assertFalse(JiraJob.objects.exists())

    def test_invalid_receipt_and_expired_claim_never_repeat_post(self):
        self.created["retData"] = {}
        self.submit()
        self.run_job()
        self.assertEqual(self.t.sync_state, "uncertain")
        self.assertIn(self.t.link_label.hex, self.t.sync_error)
        self.submit(action="retry")
        self.assertFalse(next_job())
        second = self.todo("进程中断")
        self.submit([second.pk])
        JiraJob.objects.filter(todo=second).update(
            state="running", updated_at=timezone.now() - timedelta(minutes=12)
        )
        self.run_job()
        self.assertEqual(len(self.requests), 1)
        second.refresh_from_db()
        self.assertEqual(second.sync_state, "uncertain")

    def test_lost_response_and_business_error_do_not_repeat_creation(self):
        for reply in (
            None, {"retCode": 503, "retDesc": "upstream unavailable"},
            {"code": "0500", "data": {"key": "YWFW-31"}, "msg": "private-marker"},
            {"code": "private-marker", "data": None}, {"code": "0000", "data": {"key": "OTHER-1"}},
            {"code": 0, "data": {"key": "YWFW-31"}}, {"code": "0000", "data": []},
        ):
            with self.subTest(reply=reply):
                t = self.todo("请求回执异常")
                self.created = reply
                self.submit([t.pk])
                self.run_job()
                t.refresh_from_db()
                self.assertEqual(t.sync_state, "uncertain")
                self.assertIn(t.link_label.hex, t.sync_error)
                self.assertNotIn("private-marker", t.sync_error)
                self.assertFalse(t.jira_key)
                total = len(self.requests)
                self.assertEqual(
                    self.submit([t.pk], action="retry")[0]["state"], "failed"
                )
                self.assertFalse(next_job())
                self.assertEqual(len(self.requests), total)

    def test_status_is_verbatim_and_independent_of_partial_assignee(self):
        self.queried["data"]["状态"] = " 等待会签 / Ready for review "
        self.submit()
        self.run_job()
        self.assertEqual(self.t.jira_status, " 等待会签 / Ready for review ")
        # A previously verified account must be cleared when only a display name is available.
        self.t.jira_assignee_account = "jira-other"
        self.t.save(update_fields=["jira_assignee_account"])
        self.assertTrue(can_manage_jira(self.other, self.t, self.project))

        for status, extra, display in (
            ("已完成", {"经办人": "jira-other"}, "jira-other"),
            ("已重新打开", {}, ""),
            ("处理中", {"经办人": {"name": "jira-other"}}, ""),
            ("验" * 100, {"经办人": None}, ""),
        ):
            with self.subTest(status=status):
                self.queried["data"] = {"工单号": "YWFW-31", "状态": status, **extra}
                refresh_gateway_statuses()
                self.t.refresh_from_db()
                self.assertEqual((self.t.jira_status, self.t.sync_state, self.t.sync_error), (status, "synced", ""))
                self.assertEqual((self.t.jira_assignee_account, self.t.jira_assignee_name), ("", display))
                self.assertFalse(can_manage_jira(self.other, self.t, self.project))
                self.assertEqual((self.t.status, self.t.completed_at, self.t.assignee_id), ("open", None, self.owner.pk))

    def test_new_query_receipt_first_read_and_scheduled_recovery(self):
        Todo.objects.filter(pk=self.t.pk).update(end_date="2026-12-02")
        self.created["retDesc"] = "success"
        self.queried = {"code": "0000", "data": {
            "工单号": "YWFW-31", "状态": "已关闭", "经办人": "示例经办人", "描述": None, "工作日志": [],
        }}
        self.submit(options={str(self.t.pk): {"estimate_hours": "8", "assignee": "other"}})
        self.run_job()
        self.assertEqual(self.requests[0][1], {
            "systemId": "YWFW", "issue_type": "运维支持-脚本开发",
            "summary": "待办甲", "description": "联调说明", "original_estimate": "8h",
            "start_date": "2026-12-02", "end_date": "2026-12-02",
            "assignee": "jira-other", "reporter": "jira-lead",
        })
        self.assertEqual((self.t.jira_key, self.t.jira_status, self.t.jira_assignee_name,
                          self.t.sync_state, self.t.sync_error, self.t.status),
                         ("YWFW-31", "已关闭", "示例经办人", "synced", "", "open"))
        self.queried["code"] = "0001"
        self.assertTrue(refresh_gateway_statuses())
        self.t.refresh_from_db()
        self.assertEqual(self.t.jira_status, "已关闭")
        self.assertEqual(self.t.sync_error, READBACK_FAILED)
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "处理中"}}
        self.assertFalse(refresh_gateway_statuses())
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.sync_error, self.t.jira_assignee_name), ("处理中", "", ""))
        self.queried = {"retCode": 200, "retData": {"工单号": "YWFW-31", "状态": "待验收"}}
        self.assertFalse(refresh_gateway_statuses())
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.status, self.t.sync_error), ("待验收", "open", ""))
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "已完成"}}
        self.assertFalse(refresh_gateway_statuses())
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.status, self.t.sync_error), ("已完成", "open", ""))
        self.assertEqual([path for path, _, _ in self.requests], ["/jira/create"] + ["/jira/get_issue"] * 5)
        for _, body, headers in self.requests[1:]:
            self.assertEqual(body, {"issue_key": "YWFW-31", "format": "yes"})
            self.assertNotIn("X-Request-ID", headers)

    def test_remediation_new_receipt_then_legacy_readback_sends_only_once(self):
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        project = Project.objects.create(name="演练", group=group, reporter=self.lead)
        event = ProjectEvent.objects.create(project=project, title="事件", recorder=self.lead)
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="整改", assignee=self.owner)
        self.submit()
        link = RemediationJira.objects.create(
            task=task, jira_gateway=True, payload=JiraJob.objects.get().payload, state="queued",
        )
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}, "msg": "ok"}
        self.queried = {"retCode": 200, "retData": self.queried["data"]}
        self.assertTrue(next_remediation_job())
        self.assertFalse(next_remediation_job())
        link.refresh_from_db()
        self.assertEqual((link.state, link.jira_key, link.jira_status), ("synced", "YWFW-31", "已关闭"))
        self.assertEqual([r[0] for r in self.requests], ["/jira/create", "/jira/get_issue"])
        self.assertEqual(self.requests[0][2]["X-Request-ID"], link.link_label.hex)
        self.assertEqual(self.requests[0][1]["systemId"], "YWFW")

    def test_existing_todo_and_remediation_recover_with_one_query(self):
        group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        project = Project.objects.create(name="演练", group=group, reporter=self.lead)
        event = ProjectEvent.objects.create(project=project, title="事件", recorder=self.lead)
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="整改", assignee=self.owner)
        link = RemediationJira.objects.create(
            task=task, jira_gateway=True, payload={}, state="synced", jira_key="YWFW-31",
            detail=READBACK_FAILED, jira_status="处理中",
        )
        Todo.objects.filter(pk=self.t.pk).update(
            jira_gateway=True, jira_key="YWFW-31", sync_state="synced",
            sync_error=READBACK_FAILED, jira_status="处理中",
        )
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "已关闭"}}
        self.assertFalse(refresh_gateway_statuses())
        self.t.refresh_from_db()
        link.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.sync_error, self.t.status), ("已关闭", "", "open"))
        self.assertEqual((link.jira_status, link.detail, task.done), ("已关闭", "", False))
        self.assertEqual([path for path, _, _ in self.requests], ["/jira/get_issue"])

    def test_query_rejects_mixed_receipts_and_reports_safe_reasons(self):
        data = {"工单号": "YWFW-31", "状态": "已关闭"}
        for reply, reason in (
            ([], "query_envelope"),
            ({"code": 0, "data": data}, "query_code_invalid"),
            ({"retCode": "200", "retData": data}, "query_code_invalid"),
            ({"retCode": True, "retData": data}, "query_code_invalid"),
            ({"retCode": 500, "retData": data}, "query_business_error_500"),
            ({"retCode": 200, "retData": {**data, "工单号": "OTHER-1"}}, "key_mismatch"),
            ({"code": "0300", "msg": "private-marker"}, "query_business_error_0300"),
            ({"code": "1234567"}, "query_business_error"),
            ({"code": "private-marker", "data": data}, "query_business_error"),
            ({"code": "0000", "data": [data]}, "query_data_invalid"),
            ({"retCode": 200, "retData": None}, "query_data_invalid"),
            ({"code": "0000", "data": None}, "query_data_invalid"),
            ({"code": "0000", "retData": data}, "query_mixed_envelope"),
            ({"retCode": 200, "data": data}, "query_mixed_envelope"),
            ({"code": "0000", "data": data, "retCode": 500}, "query_mixed_envelope"),
            ({"retCode": 200, "retData": data, "code": "0001"}, "query_mixed_envelope"),
            ({"code": "0000", "data": {**data, "工单号": "YWFW-32"}}, "key_mismatch"),
            ({"code": "0000", "data": {**data, "状态": "  "}}, "query_status_invalid"),
            ({"code": "0000", "data": {**data, "状态": {"name": "已完成"}}}, "query_status_invalid"),
        ):
            with self.subTest(reason=reason):
                self.queried = reply
                self.assertEqual(gateway_lookup("YWFW-31"), (None, reason))

    def test_new_create_then_old_query_and_new_refresh(self):
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}, "msg": "ok"}
        self.queried = {"retCode": 200, "retData": self.queried["data"], "retDesc": "ok"}
        self.submit()
        self.run_job()
        self.assertEqual((self.t.jira_key, self.t.jira_status, self.t.sync_state), ("YWFW-31", "已关闭", "synced"))
        self.assertEqual(self.requests[0][1]["systemId"], "YWFW")
        self.assertNotIn("project_key", self.requests[0][1])
        self.assertEqual(JiraJob.objects.get().payload["project_key"], "YWFW")
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "已恢复"}}
        self.assertFalse(refresh_gateway_statuses())
        self.t.refresh_from_db()
        self.assertEqual(self.t.jira_status, "已恢复")
        self.assertEqual([r[0] for r in self.requests], ["/jira/create", "/jira/get_issue", "/jira/get_issue"])

    def test_legacy_request_field_is_explicit_and_does_not_change_receipt_detection(self):
        self.submit()
        cfg = Path(os.environ[CONFIG_ENV])
        cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "create_system_field": "project_key"}))
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}}
        self.run_job()
        self.assertEqual(self.t.jira_key, "YWFW-31")
        self.assertEqual(self.requests[0][1]["project_key"], "YWFW")
        self.assertNotIn("systemId", self.requests[0][1])
        self.assertEqual(self.requests[0][2]["X-Request-ID"], self.t.link_label.hex)

    def test_invalid_create_field_fails_before_send(self):
        cfg = Path(os.environ[CONFIG_ENV])
        self.submit()
        cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "create_system_field": "summary"}))
        self.run_job()
        self.assertEqual(self.t.sync_state, "failed")
        self.assertEqual(self.requests, [])

    def test_query_success_code_cannot_confirm_a_create(self):
        self.created = {"code": "0000", "data": {"工单号": "YWFW-31"}}
        self.submit()
        self.run_job()
        self.assertEqual(self.t.sync_state, "uncertain")
        self.assertFalse(self.t.jira_key)
        self.assertEqual(self.submit(action="retry")[0]["state"], "failed")
        self.assertFalse(next_job())
        self.assertEqual([r[0] for r in self.requests], ["/jira/create"])

    def test_conflicting_create_receipt_needs_verification_without_retry(self):
        self.created.update({"code": "0001", "data": None})
        self.submit()
        self.run_job()
        self.assertEqual(self.t.sync_state, "uncertain")
        self.assertFalse(self.t.jira_key)
        self.assertFalse(next_job())
        self.assertEqual([path for path, _, _ in self.requests], ["/jira/create"])

    def test_formatted_query_requires_matching_issue_number_and_rejects_old_fields(self):
        self.submit()
        self.run_job()
        for data in (
            {"状态": "无工单号"},
            {"工单号": "YWFW-99", "状态": "错误工单"},
            {"工单号": "YWFW-31"},
            {"key": "YWFW-31", "fields": {"status": {"name": "旧格式"}}},
            {"工单号": "YWFW-31", "fields": {"status": {"name": "旧格式"}}},
        ):
            with self.subTest(data=data):
                self.queried["data"] = data
                self.assertTrue(refresh_gateway_statuses())
                self.t.refresh_from_db()
                self.assertEqual((self.t.jira_key, self.t.jira_status, self.t.jira_assignee_name),
                                 ("YWFW-31", "已关闭", "示例经办人"))
                self.assertEqual(self.t.sync_error, "Jira 状态查询失败，请稍后刷新查看")
        self.assertEqual([path for path, _, _ in self.requests], ["/jira/create"] + ["/jira/get_issue"] * 6)

    def test_invalid_status_or_receipt_preserves_known_fields_and_never_recreates(self):
        self.submit()
        self.run_job()
        for code, status in (
            ("0000", {}), ("0000", "  "), ("0000", 42), ("0000", "验" * 101),
            ("0000", "状态\x00无效"), ("200", "不可采信"), (503, "不可采信"),
        ):
            with self.subTest(code=code, status=status):
                self.queried = {"code": code, "message": "内部错误样例", "data": {
                    "工单号": "YWFW-31", "状态": status, "经办人": None,
                }}
                refresh_gateway_statuses()
                self.t.refresh_from_db()
                self.assertEqual((self.t.jira_key, self.t.jira_status, self.t.sync_state), ("YWFW-31", "已关闭", "synced"))
                self.assertEqual((self.t.jira_assignee_account, self.t.jira_assignee_name), ("", "示例经办人"))
                self.assertEqual(self.t.sync_error, "Jira 状态查询失败，请稍后刷新查看")
        self.assertEqual(self.submit(action="retry")[0]["state"], "linked")
        self.assertFalse(next_job())
        self.assertEqual(JiraJob.objects.count(), 1)
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "已恢复"}}
        refresh_gateway_statuses()
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.sync_state, self.t.sync_error), ("已恢复", "synced", ""))
        self.assertEqual(sum(path == "/jira/create" for path, _, _ in self.requests), 1)

    def test_failed_lookup_keeps_key_and_last_verified_fields(self):
        self.queried = {"code": "0500"}
        self.submit()
        self.run_job()
        self.assertEqual(
            (self.t.jira_key, self.t.jira_status, self.t.sync_state),
            ("YWFW-31", "", "synced"),
        )
        self.assertEqual(self.t.sync_error, "Jira 状态查询失败，请稍后刷新查看")
        self.queried = {"code": "0000", "data": {"工单号": "YWFW-31", "状态": "已关闭"}}
        refresh_gateway_statuses()
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_status, self.t.sync_error), ("已关闭", ""))
        self.queried["data"].update({"工单号": "YWFW-99", "状态": "错误工单"})
        refresh_gateway_statuses()
        self.t.refresh_from_db()
        self.assertEqual(self.t.jira_status, "已关闭")
        self.assertEqual(self.t.sync_error, "Jira 状态查询失败，请稍后刷新查看")
        self.assertEqual(sum(path == "/jira/create" for path, _, _ in self.requests), 1)

    def test_category_values_are_mapped_without_changing_other_fields(self):
        expected_categories = [
            "应急支持",
            "批次支持及处置",
            "脚本开发",
            "监控&配置优化",
            "监控告警分析",
            "特殊技术用户授权操作",
        ]
        options = self.client.get("/api/jira/create-options").json()
        self.assertEqual(
            options, {"categories": expected_categories, "default_project_key": "YWFW", "create_url_configured": True}
        )
        for number, category in enumerate(expected_categories, 1):
            with self.subTest(category=category):
                todo = self.todo(category)
                key = f"MDW-{number}"
                self.created["retData"]["key"] = key
                self.queried["data"]["工单号"] = key
                self.submit(
                    [todo.pk],
                    {str(todo.pk): {"category": category, "project_key": " mdw "}},
                )
                self.run_job()
                self.assertEqual(
                    self.requests[-2][1]["issue_type"], "运维支持-" + category
                )
                self.assertEqual(self.requests[-2][1]["systemId"], "MDW")
                todo.refresh_from_db()
                self.assertEqual(todo.jira_key, key)

    def test_duplicate_returned_key_does_not_overwrite_other_task(self):
        other = self.todo("旧关联")
        other.jira_key = "YWFW-31"
        other.save()
        self.submit()
        self.run_job()
        self.assertEqual(self.t.sync_state, "uncertain")
        self.assertIsNone(self.t.jira_key)
        self.assertIn("YWFW-31", self.t.sync_error)

    def test_custom_description_override_is_sent_to_gateway(self):
        todo = self.todo("自定义描述待办")
        self.created["retData"]["key"] = "YWFW-99"
        self.queried["data"]["工单号"] = "YWFW-99"
        custom_desc = "AI 生成的工单背景与验收要求"
        self.submit([todo.pk], {str(todo.pk): {"category": "脚本开发", "description": custom_desc}})
        self.run_job()
        self.assertEqual(self.requests[-2][1]["description"], custom_desc)
        todo.refresh_from_db()
        self.assertEqual(todo.jira_key, "YWFW-99")

    def uncertain_create(self):
        self.created = None
        self.submit()
        self.run_job()
        self.assertEqual(self.t.sync_state, "uncertain")
        self.verify_url = f"/api/jira/verification/{self.t.pk}"
        response = self.client.get(self.verify_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["request_id"], self.t.link_label.hex)
        self.assertEqual(len(self.requests), 1, "opening verification must not contact Jira")
        self.token = response.json()["token"]

    def verify(self, action, expected=200, **extra):
        data = {"action": action, "token": self.token}
        if action != "lookup":
            data["confirmed"] = True
        response = self.client.post(self.verify_url, {**data, **extra}, content_type="application/json")
        self.assertEqual(response.status_code, expected, response.content[:180])
        return response.json()

    def test_verified_resubmit_reuses_original_job_request_id_and_payload_once(self):
        self.uncertain_create()
        job = JiraJob.objects.get(todo=self.t)
        self.verify("resubmit", 400, confirmed=False)
        self.verify("resubmit", 400, confirmed=1)
        self.verify("resubmit", 400, options={"project_key": "OTHER"})
        self.assertFalse(next_job())
        self.assertEqual(self.verify("resubmit", 202)["state"], "queued")
        self.verify("resubmit", 409)
        self.assertEqual(JiraJob.objects.get(todo=self.t).pk, job.pk)
        self.assertEqual(Audit.objects.get(action="jira_verify").after["resolution"], "resubmit")
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}}
        self.run_job()
        self.assertEqual(self.t.jira_key, "YWFW-31")
        self.assertFalse(next_job())
        self.assertEqual([r[0] for r in self.requests], ["/jira/create", "/jira/create", "/jira/get_issue"])
        self.assertEqual(self.requests[0][1], self.requests[1][1])
        self.assertEqual(self.requests[1][2]["X-Request-ID"], self.t.link_label.hex)
        self.assertEqual(self.t.sync_state, "synced")

    def test_link_requires_checked_key_and_final_confirmation_without_create(self):
        self.uncertain_create()
        self.verify("link", 409, jira_key="YWFW-31")
        self.verify("lookup", 400, jira_key="OTHER-31")
        self.assertEqual(len(self.requests), 1)
        self.verify("lookup", 409, jira_key="YWFW-31")  # unrelated title
        self.queried["data"]["标题"] = self.t.title
        checked = self.verify("lookup", jira_key="YWFW-31")
        self.assertEqual(checked["jira_status"], "已关闭")
        self.assertEqual(checked["title"], self.t.title)
        token = checked["token"]
        self.verify("link", 400, jira_key="YWFW-31", token=token, confirmed=False)
        self.verify("link", 409, jira_key="YWFW-32", token=token)
        self.verify("resubmit", 409, token=token)
        self.assertEqual(self.verify("link", jira_key="YWFW-31", token=token)["state"], "synced")
        self.t.refresh_from_db()
        self.assertEqual((self.t.jira_key, self.t.jira_status, self.t.sync_error), ("YWFW-31", "已关闭", ""))
        self.assertEqual((self.t.jira_assignee_account, self.t.jira_assignee_name), ("", "示例经办人"))
        self.assertEqual(self.t.status, "open")
        self.assertEqual(JiraJob.objects.get(todo=self.t).state, "done")
        self.assertFalse(next_job())
        self.assertEqual([r[0] for r in self.requests].count("/jira/create"), 1)
        log = Audit.objects.get(action="jira_verify")
        self.assertEqual((log.actor, log.before["sync_state"], log.after["jira_key"]),
                         (self.lead.username, "uncertain", "YWFW-31"))
        self.verify("resubmit", 409)

    def test_verification_is_scoped_to_involved_managers_and_current_membership(self):
        self.uncertain_create()
        project_row = self.client.get("/api/projects").json()[0]
        self.assertEqual((project_row["jira_pending_count"], project_row["jira_pending_todo_id"]), (1, self.t.pk))
        self.assertNotIn("jira_request_id", self.client.get("/api/todos").json()[0])
        rows = self.client.get("/api/todos?include_verification=1").json()
        self.assertEqual(rows[0]["jira_request_id"], self.t.link_label.hex)
        spectator = Person.objects.create_user("spectator", role="sre")
        admin = Person.objects.create_user("admin", role="admin")
        for actor in (self.owner, spectator, admin):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(self.verify_url).status_code, 403)
            self.verify("resubmit", 403)
            self.assertNotIn("jira_pending_count", self.client.get("/api/projects").json()[0])
            self.assertNotIn("jira_request_id", self.client.get("/api/todos?include_verification=1").json()[0])
        self.project.followers.add(admin)
        self.assertEqual(self.client.get(self.verify_url).status_code, 200)
        self.verify("resubmit", 409)  # cannot reuse the original operator's token
        token = self.client.get(self.verify_url).json()["token"]
        self.project.followers.remove(admin)
        self.verify("resubmit", 403, token=token)
        self.client.logout()
        self.assertEqual(self.client.get(self.verify_url).status_code, 401)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(Audit.objects.filter(action="jira_verify").exists())

    def test_verification_rechecks_owner_version_and_unsent_result(self):
        self.uncertain_create()
        self.project.followers.remove(self.owner)
        self.verify("resubmit", 400)
        self.project.followers.add(self.owner)
        self.t.title = "本地标题已修改"
        self.t.version += 1
        self.t.save()
        self.verify("resubmit", 409)
        ctx = self.client.get(self.verify_url).json()
        self.assertEqual(ctx["original_title"], "待办甲")
        self.assertEqual(self.verify("resubmit", 202, token=ctx["token"])["state"], "queued")
        self.run_job()  # another lost response must not authorize repeating the same decision
        self.assertEqual(self.t.sync_state, "uncertain")
        self.verify("resubmit", 409, token=ctx["token"])
        self.submit(action="retry")
        self.assertFalse(next_job())
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[1][1]["summary"], "待办甲")
        self.assertEqual(self.t.title, "本地标题已修改")

    def test_verification_lookup_rejects_wrong_request_and_untrusted_receipts(self):
        self.uncertain_create()
        self.queried["data"].update({"标题": self.t.title, "建单请求编号": "another"})
        self.verify("lookup", 409, jira_key="YWFW-31")
        self.queried = {"retCode": 200, "retData": {"工单号": "YWFW-51", "状态": "已分派"}}
        self.verify("lookup", 409, jira_key="YWFW-31")
        checked = self.verify("lookup", jira_key="YWFW-51")
        self.assertFalse(checked["request_matched"])
        self.assertEqual(checked["title"], "")
        self.queried = {"code": "0001", "data": {"msg": "private-marker"}}
        message = self.verify("lookup", 502, jira_key="YWFW-31")["error"]
        self.assertNotIn("private-marker", message)
        self.assertEqual(JiraJob.objects.get(todo=self.t).state, "uncertain")
        self.assertFalse(Audit.objects.filter(action="jira_verify").exists())

    def test_verification_rechecks_key_occupied_by_todo_or_remediation(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        checked = self.verify("lookup", jira_key="YWFW-31")
        duplicate = self.todo("已有工单")
        duplicate.jira_key = "YWFW-31"
        duplicate.save()
        self.verify("link", 409, token=checked["token"], jira_key="YWFW-31")
        event = ProjectEvent.objects.create(project=self.project, title="事件")
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="整改", assignee=self.owner)
        RemediationJira.objects.create(task=task, jira_gateway=True, state="synced", jira_key="YWFW-32", payload={})
        self.verify("lookup", 409, jira_key="YWFW-32")
        self.assertEqual(len(self.requests), 2)
        self.assertFalse(Audit.objects.filter(action="jira_verify").exists())

    def test_verification_refuses_unrelated_or_closed_jobs(self):
        self.uncertain_create()
        for field, bad, original in [
            ("jira_gateway", False, True), ("sync_state", "failed", "uncertain"),
            ("jira_key", "YWFW-1", None),
        ]:
            Todo.objects.filter(pk=self.t.pk).update(**{field: bad})
            self.verify("resubmit", 409)
            Todo.objects.filter(pk=self.t.pk).update(**{field: original})
        for field, bad, original in [("action", "update", "create"), ("state", "running", "uncertain")]:
            JiraJob.objects.filter(todo=self.t).update(**{field: bad})
            self.verify("resubmit", 409)
            JiraJob.objects.filter(todo=self.t).update(**{field: original})
        Project.objects.filter(pk=self.project.pk).update(status="paused")
        self.verify("resubmit", 409)
        Project.objects.filter(pk=self.project.pk).update(status="active")
        Milestone.objects.filter(pk=self.ms.pk).update(deleted=True)
        self.verify("resubmit", 404)
        self.assertEqual(len(self.requests), 1)

    def test_key_conflict_after_create_cannot_authorize_duplicate_creation(self):
        occupied = self.todo("已关联")
        occupied.jira_key = "YWFW-31"
        occupied.save()
        self.submit()
        self.run_job()
        self.verify_url = f"/api/jira/verification/{self.t.pk}"
        ctx = self.client.get(self.verify_url).json()
        self.assertEqual(ctx["reported_key"], "YWFW-31")
        self.token = ctx["token"]
        self.verify("resubmit", 409)
        self.verify("lookup", 409, jira_key="YWFW-32")
        self.assertFalse(next_job())
        self.assertEqual(len(self.requests), 1)

    def test_verified_original_request_blocks_old_and_fresh_resubmits(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        self.queried["data"]["建单请求编号"] = self.t.link_label.hex
        checked = self.verify("lookup", jira_key="YWFW-31")
        self.assertTrue(checked["request_matched"])
        self.verify("link", 409, jira_key="YWFW-31", token=checked["token"] + "x")
        self.verify("resubmit", 409)
        current = self.client.get(self.verify_url).json()
        self.assertEqual(current["reported_key"], "YWFW-31")
        self.verify("resubmit", 409, token=current["token"])
        self.verify("lookup", 409, token=current["token"], jira_key="YWFW-51")
        self.assertFalse(next_job())
        self.verify("link", token=checked["token"], jira_key="YWFW-31")
        log = Audit.objects.get(action="jira_verify")
        self.assertTrue(log.after["request_matched"])
        self.assertTrue(log.after["title_matched"])
        self.assertEqual(len(self.requests), 2)

    def test_matching_request_with_changed_title_blocks_both_link_and_resubmit(self):
        self.uncertain_create()
        self.queried["data"]["建单请求编号"] = self.t.link_label.hex
        self.verify("lookup", 409, jira_key="YWFW-31")
        self.verify("resubmit", 409)
        self.assertEqual(self.client.get(self.verify_url).json()["reported_key"], "YWFW-31")
        self.assertFalse(next_job())

    def test_verification_expired_cross_todo_and_invalid_tokens_fail_closed(self):
        self.uncertain_create()
        import time
        with patch("django.core.signing.time.time", return_value=time.time() + 605):
            self.verify("resubmit", 409)
        for token in ("", "*invalid*", "a" * 8193, None, 12):
            self.verify("resubmit", 409, token=token)
        other = self.todo("同项目另一条")
        job = JiraJob.objects.get(todo=self.t)
        other.sync_state, other.jira_gateway = "uncertain", True
        other.save()
        JiraJob.objects.create(todo=other, action=job.action, state=job.state, payload=job.payload)
        self.verify_url = f"/api/jira/verification/{other.pk}"
        self.verify("resubmit", 409)
        self.assertEqual(len(self.requests), 1)

    def test_verification_refuses_legacy_admin_disabled_owner_and_incomplete_payload(self):
        self.uncertain_create()
        old_admin = Person.objects.create_user("former", role="admin")
        self.project.followers.add(old_admin)
        self.client.force_login(old_admin)
        self.assertEqual(self.client.get(self.verify_url).status_code, 403)
        self.client.force_login(self.lead)
        Person.objects.filter(pk=self.owner.pk).update(is_active=False)
        self.verify("resubmit", 400)
        Person.objects.filter(pk=self.owner.pk).update(is_active=True)
        job = JiraJob.objects.get(todo=self.t)
        del job.payload["reporter"]
        job.save()
        self.assertEqual(self.client.get(self.verify_url).status_code, 409)
        self.assertFalse(next_job())

    def test_remediation_worker_cannot_take_manually_verified_ordinary_key(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        checked = self.verify("lookup", jira_key="YWFW-31")
        self.verify("link", token=checked["token"], jira_key="YWFW-31")
        event = ProjectEvent.objects.create(project=self.project, title="事件")
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="整改", assignee=self.owner)
        job = RemediationJira.objects.create(task=task, jira_gateway=True,
                                             payload=JiraJob.objects.get(todo=self.t).payload)
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}}
        self.assertTrue(next_remediation_job())
        job.refresh_from_db()
        self.assertEqual((job.state, job.jira_key), ("uncertain", None))
        self.assertFalse(next_remediation_job())
        self.assertEqual(Todo.objects.get(pk=self.t.pk).jira_key, "YWFW-31")

    def test_resubmit_receipt_cannot_take_key_bound_to_remediation(self):
        self.uncertain_create()
        event = ProjectEvent.objects.create(project=self.project, title="事件")
        case = EventRemediation.objects.create(manual_event=event, owner=self.owner)
        task = RemediationTask.objects.create(remediation=case, plan="short", title="整改", assignee=self.owner)
        RemediationJira.objects.create(task=task, jira_gateway=False, payload={}, state="synced", jira_key="YWFW-31")
        self.verify("resubmit", 202)
        self.created = {"code": "0000", "data": {"key": "YWFW-31"}}
        self.run_job()
        self.assertEqual((self.t.sync_state, self.t.jira_key), ("uncertain", None))
        ctx = self.client.get(self.verify_url).json()
        self.assertEqual(ctx["reported_key"], "YWFW-31")
        self.verify("resubmit", 409, token=ctx["token"])
        self.assertFalse(next_job())

    def test_original_number_is_retained_when_issue_status_is_missing(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        del self.queried["data"]["状态"]
        unavailable = self.verify("lookup", 502, jira_key="YWFW-31")
        self.assertIn("reference", unavailable)
        self.queried["data"]["建单请求编号"] = self.t.link_label.hex
        response = self.verify("lookup", 409, jira_key="YWFW-31")
        self.assertIn("原请求已建单", response["error"])
        self.assertEqual(response["reported_key"], "YWFW-31")
        current = self.client.get(self.verify_url).json()
        self.assertEqual(current["reported_key"], "YWFW-31")
        for token in (self.token, current["token"]):
            self.verify("resubmit", 409, token=token)
        self.assertFalse(next_job())
        self.queried["data"]["状态"] = "进行中"
        result = self.verify("lookup", jira_key="YWFW-31")
        self.verify("link", token=result["token"], jira_key="YWFW-31")

    def test_newer_lookup_invalidates_old_receipt_even_when_new_check_fails(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        first = self.verify("lookup", jira_key="YWFW-31")
        self.queried["data"]["建单请求编号"] = "another-create"
        self.verify("lookup", 409, jira_key="YWFW-31")
        self.verify("link", 409, token=first["token"], jira_key="YWFW-31")
        self.queried["data"].pop("建单请求编号")
        second = self.verify("lookup", jira_key="YWFW-31")
        self.queried["data"]["systemId"] = "OTHER"
        self.verify("lookup", 409, jira_key="YWFW-31")
        self.verify("link", 409, token=second["token"], jira_key="YWFW-31")
        self.assertFalse(Audit.objects.filter(action="jira_verify").exists())

    def test_lookup_lease_survives_mysql_json_timestamp_roundtrip(self):
        self.uncertain_create()
        self.queried["data"]["标题"] = self.t.title
        with patch("ops.jira_verification.time") as clock:
            clock.time.return_value = 1798511195.0000021
            checked = self.verify("lookup", jira_key="YWFW-31")
        self.verify("link", token=checked["token"], jira_key="YWFW-31")
