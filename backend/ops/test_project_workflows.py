from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from openpyxl import load_workbook

from .authentication import EMERGENCY_GROUP
from .incident_collector import collect_incidents, collect_initial_periods
from .models import (
    Audit,
    CopiedReport,
    Incident,
    JiraJob,
    Meeting,
    Milestone,
    Person,
    Project,
    ProjectEvent,
    ProjectGroup,
    Todo,
)
from .test_login_encryption import encrypted_login


class ProjectWorkflows(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create_user(
            "admin", role="admin", password="local-qa-pass"
        )
        cls.admin.groups.add(Group.objects.get_or_create(name=EMERGENCY_GROUP)[0])
        cls.sre = Person.objects.create_user("sre.fixture", role="sre")
        cls.member = Person.objects.create_user("member.fixture")
        cls.outside = Person.objects.create_user("other.fixture")
        cls.project = Project.objects.create(name="项目甲", reporter=cls.sre)
        cls.project.followers.add(cls.member, cls.sre)
        cls.ms = Milestone.objects.create(project=cls.project, title="阶段甲")
        cls.task = Todo.objects.create(
            title="团队待办", milestone=cls.ms, assignee=cls.member
        )
        cls.foreign = Project.objects.create(name="项目乙", reporter=cls.outside)
        cls.foreign.followers.add(cls.outside)
        cls.other_ms = Milestone.objects.create(project=cls.foreign, title="阶段乙")
        cls.other_task = Todo.objects.create(
            title="另组待办", milestone=cls.other_ms, assignee=cls.outside
        )

    def setUp(self):
        self.client.force_login(self.sre)

    def submit(self, method, path, data, code):
        res = getattr(self.client, method)(
            "/api/" + path, data, content_type="application/json"
        )
        self.assertEqual(res.status_code, code, res.content[:350])
        return res.json() if res.content else None

    @override_settings(
        OPS_AUTH_MODE="mixed",
        AUTHENTICATION_BACKENDS=[
            "ops.authentication.DomainBackend",
            "ops.authentication.IntranetAdminBackend",
        ],
    )
    @patch("ops.directory.authenticate")
    def test_intranet_admin_is_local_and_employees_only_bind_ad(self, bind):
        for ip in ["192.0.2.7", "198.51.100.5"]:
            browser = Client(enforce_csrf_checks=True)
            response = encrypted_login(
                browser, "Admin", "local-qa-pass", REMOTE_ADDR=ip
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["user"]["role"], "admin")
            self.assertEqual(
                browser.get("/api/session", REMOTE_ADDR="203.0.113.8").json()["user"][
                    "id"
                ],
                "admin",
            )
        self.assertEqual(
            encrypted_login(Client(), "admin", "incorrect").status_code, 401
        )
        bind.assert_not_called()
        bind.return_value = self.member.username
        self.assertEqual(
            encrypted_login(Client(), self.member.username, "domain-only").status_code,
            200,
        )
        bind.assert_called_once_with(self.member.username, "domain-only")
        bind.side_effect = RuntimeError
        self.assertEqual(
            encrypted_login(Client(), self.member.username, "domain-only").status_code,
            503,
        )

    def test_milestone_bounds_and_project_shrink(self):
        project = self.project
        project.start_date = date(2026, 3, 1)
        project.end_date = date(2026, 3, 20)
        project.save()
        draft = {"title": "边界校验", "project_id": project.pk}
        self.submit("post", "milestones", {**draft, "end_date": "2026-02-28"}, 400)
        self.submit("post", "milestones", {**draft, "start_date": "2026-03-21"}, 400)
        created = self.submit("post", "milestones", {
            **draft, "start_date": "2026-03-01", "end_date": "2026-03-20",
        }, 201)
        self.submit("patch", f"milestones/{created['id']}", {
            "version": created["version"], "end_date": "2026-03-21",
        }, 400)
        self.submit("patch", f"projects/{project.pk}", {
            "version": project.version, "start_date": "2026-03-02",
        }, 400)
        project.refresh_from_db()
        self.assertEqual(project.start_date, date(2026, 3, 1))

    def test_archive_hide_delete_restore_and_frozen_meeting(self):
        p = self.project.pk
        self.submit(
            "patch", f"projects/{p}", {"version": 1, "status": "completed"}, 200
        )
        self.submit("delete", f"projects/{p}", {"version": 2}, 403)
        self.client.force_login(self.admin)
        meeting = Meeting.objects.create(
            host=self.sre,
            title="会议",
            kind="week",
            start_date=date.today(),
            end_date=date.today(),
            status="live",
            agenda=[{"project_id": p, "minutes": 5}],
        )
        self.submit("delete", f"projects/{p}", {"version": 2}, 409)
        frozen = self.submit("post", f"meetings/{meeting.pk}/end", {"version": 1}, 200)
        self.assertTrue(frozen["projects"])
        job = JiraJob.objects.create(todo=self.task, action="create", state="uncertain")
        self.submit("delete", f"projects/{p}", {"version": 2}, 409)
        job.state = "done"
        job.save()
        self.task.jira_key = "FIX-1"
        self.task.save()
        self.submit("delete", f"projects/{p}", {"version": 2}, 204)
        for path in (
            f"projects/{p}",
            f"milestones/{self.ms.pk}",
            f"todos/{self.task.pk}",
        ):
            self.assertEqual(self.client.get("/api/" + path).status_code, 404)
        self.assertEqual(self.client.get("/api/projects?deleted=1").json()[0]["id"], p)
        self.assertEqual(
            self.client.get(f"/api/meetings/{meeting.pk}").json()["projects"],
            frozen["projects"],
        )
        self.submit("post", f"projects/{p}/restore", {"version": 3}, 200)
        self.assertEqual(
            self.client.get(f"/api/todos/{self.task.pk}").json()["jira_key"], "FIX-1"
        )

    def test_two_meetings_copy_summary_independently(self):
        p = self.project.pk
        dates = {"start_date": "2026-12-01", "end_date": "2026-12-09"}
        summary = self.submit(
            "post",
            f"projects/{p}/summaries",
            {**dates, "progress": "原稿", "risk": "风险"},
            201,
        )
        self.submit(
            "post",
            f"projects/{self.foreign.pk}/summaries",
            {**dates, "progress": "外部"},
            403,
        )
        form = {
            **dates,
            "kind": "week",
            "summary_ids": [summary["id"]],
            "attendees": [self.sre.username],
        }
        a, b = [self.submit("post", "meetings", form, 201) for _ in range(2)]
        self.submit("post", "meetings", {**form, "start_date": "2020-01-01", "end_date": "2020-01-02"}, 409)
        self.assertEqual(CopiedReport.objects.count(), 2)
        self.submit(
            "post",
            f"meetings/{a['id']}/report",
            {
                "project_id": p,
                "version": a["version"],
                "report_version": 1,
                "progress": "会中修订",
                "submitted": True,
            },
            200,
        )
        self.assertEqual(
            self.client.get(f"/api/projects/{p}/summaries").json()[0]["progress"],
            "原稿",
        )
        row = next(
            r
            for r in self.client.get(f"/api/meetings/{b['id']}").json()["projects"]
            if r["id"] == p
        )
        self.assertEqual(row["report"]["progress"], "原稿")

        path = f"projects/{p}/summaries/{summary['id']}"
        self.client.force_login(self.member)
        self.submit("delete", path, {"version": summary["version"]}, 403)
        self.client.force_login(self.sre)
        self.submit("delete", path, {"version": 0}, 409)
        self.submit("delete", path, {"version": summary["version"]}, 204)
        self.submit("delete", path, {"version": summary["version"]}, 404)
        self.assertEqual(self.client.get(f"/api/projects/{p}/summaries").json(), [])
        for meeting, expected in [(a, "会中修订"), (b, "原稿")]:
            item = self.client.get(f"/api/meetings/{meeting['id']}").json()["projects"][0]
            self.assertEqual(item["report"]["progress"], expected)
            self.assertEqual(item["report"]["submitted"], meeting == a)

    @patch.dict("os.environ", {"OPS_INCIDENT_QUERY_URL": "http://example.invalid/events", "OPS_INCIDENT_TIME_FIELD": "time"})
    @patch("ops.incident_collector.request_incidents")
    def test_manual_collection_respects_scope_window_and_existing_events(self, fetch):
        group = ProjectGroup.objects.get(kind="events")
        Project.objects.filter(pk__in=[self.project.pk, self.foreign.pk]).update(
            group=group, event_system_ids=["SYS_A", "SYS_B"]
        )
        path = f"projects/{self.project.pk}/events/collect"
        payload = {"system_id": "SYS_A", "start_time": "2026-08-01T00:00:00+08:00",
                   "end_time": "2026-08-31T23:59:59+08:00"}
        self.client.force_login(self.member)
        self.submit("post", path, payload, 403)
        self.client.force_login(self.sre)
        self.submit("post", f"projects/{self.foreign.pk}/events/collect", payload, 403)
        self.submit("post", path, {**payload, "system_id": "OTHER"}, 400)
        self.submit("post", path, {**payload, "start_time": payload["end_time"]}, 400)
        fetch.assert_not_called()

        fetch.return_value = [{"jiraKey": "INC-PROD", "time": "1787646854352",
                               "occurredAt": "2026-08-01T00:00:00+08:00"}, {}]
        self.assertEqual(self.submit("post", path, payload, 200),
                         {"received": 2, "added": 1, "existing": 0, "skipped": 1})
        _, system, start, end = fetch.call_args.args
        self.assertEqual((system, start.isoformat(), end.isoformat()),
                         ("SYS_A", payload["start_time"], payload["end_time"]))
        with patch.dict("os.environ", {"OPS_INCIDENT_TIME_FIELD": "occurredAt"}):
            fetch.return_value = [{"jiraKey": "INC-PROD", "time": 1787646855352}]
            second = self.submit("post", path, {**payload, "system_id": "SYS_B"}, 200)
        self.assertEqual((second["added"], second["existing"]), (0, 1))
        record = ProjectEvent.objects.select_related("incident").get()
        self.assertEqual(record.project_id, self.project.pk)
        self.assertEqual(record.incident.system_ids, ["SYS_A", "SYS_B"])
        self.assertEqual(record.occurred_at.isoformat(), "2026-08-25T08:34:15.352000+00:00")
        fetch.side_effect = TimeoutError
        self.submit("post", path, payload, 502)
        self.assertEqual(ProjectEvent.objects.count(), 1)

    @patch.dict("os.environ", {"OPS_INCIDENT_QUERY_URL": "http://example.invalid/events"})
    @patch("ops.incident_collector.request_incidents")
    def test_event_project_first_collection_uses_saved_period_once(self, fetch):
        group = ProjectGroup.objects.get(kind="events")
        payload = {"name": "历史巡检", "followers": [self.sre.username], "group_id": group.pk, "event_system_ids": ["ERR", "SYS", "SYS"],
                   "start_date": "2026-08-02", "end_date": "2026-08-02"}
        saved = self.submit("post", "projects", payload, 201)
        tasks = Audit.objects.filter(action="initial_collect")
        self.assertEqual(tasks.filter(result="queued").count(), 2)
        fetch.assert_not_called()
        self.submit("patch", f"projects/{saved['id']}", {"version": saved["version"], "end_date": "2026-08-03"}, 200)
        self.submit("post", "projects", {**payload, "name": "缺日期", "end_date": None}, 201)
        self.submit("post", "projects", {**payload, "name": "无系统", "event_system_ids": []}, 201)
        self.submit("post", "projects", {"name": "普通项目", "followers": [self.sre.username]}, 201)
        fetch.side_effect = [TimeoutError(), [{"jiraKey": "FIRST-1", "time": "1785646800000"}]]
        collect_initial_periods()
        collect_initial_periods()
        self.assertEqual([call.args[1] for call in fetch.call_args_list], ["ERR", "SYS"])
        for call in fetch.call_args_list:
            start, end = call.args[2:]
            self.assertEqual((str(start), str(end)), ("2026-08-02 00:00:00", "2026-08-02 23:59:59"))
        self.assertEqual(list(tasks.order_by("pk").values_list("result", flat=True)), ["failed", "success"])
        self.assertEqual(ProjectEvent.objects.get().project_id, saved["id"])
        status = self.client.get(f"/api/projects/{saved['id']}/events/initial-status").json()
        self.assertEqual(status, {"total": 2, "pending": 0, "failed": 1, "skipped": 0, "configured": True})
        cancelled = self.submit("post", "projects", {**payload, "name": "移除系统"}, 201)
        self.submit("patch", f"projects/{cancelled['id']}", {"version": cancelled["version"], "event_system_ids": []}, 200)
        collect_initial_periods()
        self.assertEqual(tasks.filter(result="skipped").count(), 2)
        self.assertEqual(fetch.call_count, 2)

    def test_custom_project_group_is_atomic_and_reused(self):
        base = {"name": "监控巡检", "followers": [self.sre.username], "group_name": "  日常巡检  "}
        self.submit("post", "projects", {**base, "start_date": "bad"}, 400)
        self.assertFalse(ProjectGroup.objects.filter(name="日常巡检").exists())
        saved = self.submit("post", "projects", base, 201)
        group = ProjectGroup.objects.get(name="日常巡检")
        self.assertEqual((saved["group_id"], group.kind), (group.pk, "standard"))
        second = self.submit("patch", f"projects/{self.project.pk}", {"group_name": "日常巡检", "version": 1}, 200)
        self.assertEqual(second["group_id"], group.pk)
        self.assertEqual(Audit.objects.filter(object_type="ProjectGroup", action="create", object_id=str(group.pk)).count(), 1)
        self.submit("post", "projects", {**base, "group_name": "事件维护"}, 400)
        self.submit("post", "projects", {**base, "group_id": group.pk}, 400)
        group.active = False
        group.save(update_fields=["active"])
        self.submit("post", "projects", base, 409)
        Project.objects.filter(pk=self.project.pk).update(reporter=self.member)
        self.client.force_login(self.member)
        self.submit("patch", f"projects/{self.project.pk}", {"group_name": "另一组", "version": second["version"]}, 403)
        self.assertFalse(ProjectGroup.objects.filter(name="另一组").exists())

    def test_project_import_scope_and_meeting_permissions(self):
        self.client.force_login(self.outside)
        meeting = Meeting.objects.create(title="本场会议", host=self.outside, status="live", kind="week",
                                         start_date=date.today(), end_date=date.today(), agenda=[{"project_id": self.project.pk}])
        scope = f"project_id={self.project.pk}&meeting_id={meeting.pk}"
        template = "/api/todos/import/template?"
        def references(query):
            book = load_workbook(BytesIO(self.client.get(template + query).content))
            return list(book["里程碑参考"].values)[1:]
        self.assertEqual(references(f"project_id={self.project.pk}"), [])
        self.assertEqual(references(scope), [(self.project.name, self.ms.title, self.ms.pk)])
        book = load_workbook(BytesIO(self.client.get(template + scope).content))

        def workbook_bytes():
            buf = BytesIO()
            book.save(buf)
            return buf.getvalue()

        def submit_file(mode, query, content, token=""):
            return self.client.post(f"/api/todos/import/excel?mode={mode}&{query}",
                                    {"file": SimpleUploadedFile("待办.xlsx", content), "preview_key": token})

        book.active.append([self.ms.pk, "会议待办", self.member.username])
        book.active.append([self.other_ms.pk, "其他项目的待办", self.outside.username])
        invalid = submit_file("preview", scope, workbook_bytes()).json()
        self.assertFalse(invalid["valid"])
        self.assertEqual(invalid["rows"][1]["project_name"], "")
        book.active.delete_rows(3)
        file = workbook_bytes()
        self.assertFalse(submit_file("preview", f"project_id={self.project.pk}", file).json()["valid"])
        preview = submit_file("preview", scope, file).json()
        self.assertTrue(preview["valid"])
        token = preview["preview_key"]
        self.assertEqual(submit_file("commit", "", file, token).status_code, 409)
        self.assertEqual(submit_file("commit", f"project_id={self.foreign.pk}", file, token).status_code, 409)
        meeting.status = "ended"
        meeting.save()
        self.assertEqual(submit_file("commit", scope, file, token).status_code, 422)
        self.assertFalse(Todo.objects.filter(title="会议待办").exists())

    def test_team_export_others_only_matches_team_filter(self):
        Todo.objects.create(title="本人待办", milestone=self.ms, assignee=self.sre)
        book = load_workbook(BytesIO(self.client.get("/api/todos/export?scope=team&others_only=1").content))
        self.assertEqual([row[3] for row in list(book.active.values)[1:]], [self.task.title])

    def test_excel_scopes_and_repeated_commit(self):
        self.assertEqual(self.client.get("/api/todos?scope=mine").json(), [])
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/todos?scope=team").json()],
            [self.task.pk],
        )
        raw = self.client.get("/api/todos/import/template").content
        book = load_workbook(BytesIO(raw))
        self.assertIn("里程碑参考", book.sheetnames)

        def upload():
            buf = BytesIO()
            book.save(buf)
            return SimpleUploadedFile("待办.xlsx", buf.getvalue())

        book.active.append([self.ms.pk, "=按文字显示", self.member.username, "中"])
        # Excel stores a leading equals as a formula unless explicitly typed as text.
        book.active["B2"].data_type = "s"
        file = upload().read()
        path = "/api/todos/import/excel?mode="

        def send(mode, token=""):
            return self.client.post(
                path + mode,
                {"file": SimpleUploadedFile("待办.xlsx", file), "preview_key": token},
            )

        preview = send("preview").json()
        self.assertTrue(preview["valid"], preview)
        self.assertEqual(preview["rows"][0]["project_name"], self.project.name)
        self.assertEqual(preview["rows"][0]["milestone_title"], self.ms.title)
        self.assertEqual(Todo.objects.count(), 2)
        for _ in range(2):
            self.assertEqual(
                send("commit", preview["preview_key"]).json()["created"], 1
            )
        self.assertEqual(Todo.objects.count(), 3)
        self.client.force_login(self.outside)
        self.assertFalse(send("preview").json()["valid"])
        self.assertEqual(send("commit", preview["preview_key"]).status_code, 409)
        self.client.force_login(self.sre)
        exported = load_workbook(
            BytesIO(self.client.get("/api/todos/export?scope=team").content)
        ).active
        self.assertEqual(exported.max_row, 3)
        self.assertEqual(exported["D3"].data_type, "s")

    def test_non_admin_cannot_newly_assign_reserved_account(self):
        base = {"version": 1}
        self.project.followers.add(self.admin)
        self.submit(
            "patch", f"projects/{self.project.pk}", {**base, "reporter": "admin"}, 403
        )
        self.submit(
            "post",
            "milestones",
            {"project_id": self.project.pk, "title": "里程碑", "assignee": "admin"},
            403,
        )
        self.submit(
            "post",
            "todos",
            {"milestone_id": self.ms.pk, "title": "任务", "assignee": "admin"},
            403,
        )
        self.submit(
            "post",
            "meetings",
            {
                "start_date": "2026-12-01",
                "end_date": "2026-12-09",
                "kind": "week",
                "attendees": ["admin"],
            },
            403,
        )
        self.assertFalse(Meeting.objects.exists())

    def test_uninvolved_sre_host_keeps_live_agenda_rights(self):
        meeting = Meeting.objects.create(
            host=self.sre,
            kind="week",
            title="跨组周会",
            status="live",
            start_date=date.today(),
            end_date=date.today(),
            agenda=[{"project_id": self.foreign.pk, "minutes": 5}],
        )
        self.submit(
            "patch",
            f"todos/{self.other_task.pk}",
            {"version": 1, "title": "会外修改"},
            403,
        )
        self.submit(
            "patch",
            f"todos/{self.other_task.pk}",
            {"version": 1, "title": "会上修改", "meeting_id": meeting.pk},
            200,
        )
        self.submit(
            "post",
            f"meetings/{meeting.pk}/report",
            {
                "version": 1,
                "project_id": self.foreign.pk,
                "report_version": 0,
                "progress": "议程内临时汇报",
            },
            200,
        )
        self.submit("post", f"meetings/{meeting.pk}/end", {"version": 2}, 200)
        self.submit(
            "patch",
            f"todos/{self.other_task.pk}",
            {"version": 2, "title": "会后修改", "meeting_id": meeting.pk},
            409,
        )
        self.submit(
            "patch",
            f"todos/{self.other_task.pk}",
            {"version": 2, "title": "会后修改"},
            403,
        )

    @patch.dict(
        "os.environ", {"OPS_INCIDENT_QUERY_URL": "https://example.invalid/events"}
    )
    @patch("ops.incident_collector.request_incidents")
    def test_collection_dedup_time_and_export(self, fetch):
        group, _ = ProjectGroup.objects.get_or_create(
            name="模拟事件", defaults={"kind": "events"}
        )
        self.project.group, self.project.event_system_ids = group, ["SYS_A", "SYS_B"]
        self.project.save()
        row = {
            "jiraKey": "INC-TEST-1",
            "system": "清算核心",
            "eventReason": "模拟网络告警",
            "occurredAt": "2026-12-09 01:00:00",
            "eventReasonType": "1",
            "AffectedService": "模拟服务",
            "handleProcess": "恢复",
            "level": "提示",
        }
        fetch.return_value = [row, {"jiraKey": "INC-TEST-2", "eventReason": "待补录"}]
        for _ in range(2):
            collect_incidents()
        self.assertEqual(fetch.call_count, 4)
        _, _, start, end = fetch.call_args.args
        self.assertEqual((end - start).total_seconds(), 86400)
        self.assertEqual(
            (Incident.objects.count(), ProjectEvent.objects.count()), (2, 2)
        )
        path = f"/api/projects/{self.project.pk}/events"
        rows = self.client.get(path).json()
        timed = next(x for x in rows if x["jira_key"] == row["jiraKey"])
        self.assertEqual(self.client.get(path, {"q": "模拟服务"}).json(), [timed])
        self.assertEqual(timed["system_ids"], ["SYS_A", "SYS_B"])
        self.assertEqual(timed["system"], "清算核心")
        self.assertEqual(self.client.get(path, {"q": "清算核心"}).json(), [timed])
        self.assertIsNotNone(timed["occurred_at"])
        untimed = next(x for x in rows if not x["occurred_at"])
        edit_path = f"projects/{self.project.pk}/events/{untimed['id']}"
        value = {"version": untimed["version"], "occurred_at": "2026-12-09T02:00:00+08:00"}
        self.client.force_login(self.member)
        self.submit("patch", edit_path, value, 403)
        self.client.force_login(self.sre)
        saved = self.submit("patch", edit_path, value, 200)
        self.submit("patch", edit_path, {**value, "version": saved["version"]}, 409)
        collect_incidents()
        fetch.side_effect = OSError
        collect_incidents()
        self.assertEqual(ProjectEvent.objects.count(), 2)
        result = self.client.get(
            path + "/export?start_date=2026-12-09&end_date=2026-12-09"
        )
        self.assertEqual(result.status_code, 200)
        sheet = load_workbook(BytesIO(result.content)).active
        self.assertEqual(sheet.max_row, 3)
        self.assertEqual((sheet["L1"].value, sheet["L2"].value), ("事件系统", "清算核心"))
        self.assertEqual(
            self.client.get(
                path + "/export?start_date=2025-01-01&end_date=2026-01-01"
            ).status_code,
            400,
        )
