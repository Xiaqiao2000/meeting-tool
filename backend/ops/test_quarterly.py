from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from importlib import import_module
from io import BytesIO
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone
from docx import Document
from docx.oxml.ns import qn

from . import quarterly
from .models import (
    Audit, EventRemediation, Incident, Milestone, Person, Project, ProjectEvent, ProjectGroup,
    ProjectNote, QuarterlyEdition, QuarterlySummary, RemediationTask, Todo, WorkHistory,
)


def at(value):
    return patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime.fromisoformat(value)))


def metrics(data):
    return {metric["key"]: metric["value"] for metric in data["metrics"]}


def sections(data):
    return {part["key"]: part["text"] for part in data["sections"]}


class QuarterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Person.objects.create(username="owner", first_name="甲", role="sre")
        cls.other = Person.objects.create(username="other", first_name="乙")
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.outside = Person.objects.create(username="outside", role="sre")
        cls.pending = Person.objects.create(username="pending", role="pending")
        with at("2025-08-01"):
            cls.project = Project.objects.create(name="项目甲", reporter=cls.user)
            cls.project.followers.add(cls.user, cls.other)
            cls.milestone = Milestone.objects.create(project=cls.project, title="节点一")
            group = ProjectGroup.objects.create(name="事件项目组", kind="events")
            cls.event_project = Project.objects.create(name="事件项目甲", group=group, reporter=cls.other)
            cls.event_project.followers.add(cls.user)
            cls.second = Project.objects.create(name="事件项目乙", group=group, reporter=cls.user)
        cls.url = "/api/quarterly/personal/2025/4"
        cls.project_url = "/api/quarterly/project/2025/4"

    def setUp(self):
        self.client.force_login(self.user)

    def get(self, path=None, status=200, **params):
        response = self.client.get(path or self.url, params)
        self.assertEqual(response.status_code, status, response.content[:350])
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def write(self, action, version, status=200, project=None, path=None, **payload):
        url = path or self.url
        if project:
            url = self.project_url + f"?project_id={project.pk}"
        response = self.client.post(url, {"action": action, "version": version, **payload},
                                    content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:400])
        return response.json()

    def task(self, **fields):
        return Todo.objects.create(title="容量核对", assignee=self.user, milestone=self.milestone, **fields)

    def test_local_quarter_rollover_due_date_and_changes_after_cutoff(self):
        with at("2025-09-30T23:59:59.999999"):
            task = self.task(end_date=date(2025, 9, 29))
        with at("2025-10-01T00:00:00"):
            task.status, task.completed_at = "done", timezone.now()
            task.save()
        with at("2025-12-31T23:59:59.999999"):
            carried = self.task(end_date=date(2025, 12, 31))
            ProjectNote.objects.create(title="部署记录", content="变更", project=self.project, author=self.user)
        with at("2026-01-01T00:00:00"):
            carried.status, carried.completed_at = "done", timezone.now()
            carried.end_date = date(2026, 1, 5)
            carried.save()
            self.project.name = "更名甲"
            self.project.save()
        with at("2026-01-02"):
            carried.assignee = self.other
            carried.save()
            task.assignee = self.other
            task.deleted = True
            task.save()
        q3 = self.get("/api/quarterly/personal/2025/3")
        self.assertEqual((metrics(q3)["open"], metrics(q3)["todos"]), (1, 0))
        self.assertIn("逾期 1 天", sections(q3)["risks"])
        q4 = self.get()
        self.assertEqual(metrics(q4), {"projects": 1, "todos": 1, "fixes": 0, "open": 1})
        self.assertIn("项目甲", sections(q4)["results"])
        self.assertNotIn("更名甲", sections(q4)["results"])
        self.assertIn("部署记录", sections(q4)["results"])
        row = self.get(self.url + "/evidence", filter="open")["items"][0]
        self.assertEqual((row["due_date"], row["late"]), ("2025-12-31", False))
        first = self.get("/api/quarterly/personal/2026/1")
        self.assertEqual(metrics(first)["todos"], 1)
        self.client.force_login(self.other)
        self.assertEqual(metrics(self.get("/api/quarterly/personal/2026/1"))["todos"], 0)
        self.assertEqual(metrics(self.get(self.project_url, project_id=self.project.pk))["on_time"], 0)

    def test_reopen_transfer_and_recompletion_counts_once_per_cutoff(self):
        with at("2025-12-03"):
            task = self.task()
        path = f"/api/todos/{task.pk}"
        for version, (stamp, change) in enumerate([
            ("2025-12-05", {"status": "done"}), ("2025-12-10", {"status": "open"}),
            ("2025-12-12", {"status": "done"}), ("2026-01-01", {"status": "open", "assignee": "other"}),
            ("2026-04-01", {"status": "done"}),
        ], start=1):
            with at(stamp):
                resp = self.client.patch(path, {"version": version, **change}, content_type="application/json")
                self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertEqual(metrics(self.get())["todos"], 1)
        evidence = self.get(self.url + "/evidence")["items"]
        self.assertEqual((len(evidence), evidence[0]["day"]), (1, "2025-12-12"))
        self.assertEqual(metrics(self.get("/api/quarterly/personal/2026/1"))["open"], 0)
        self.client.force_login(self.other)
        self.assertEqual(metrics(self.get("/api/quarterly/personal/2026/1"))["open"], 1)
        self.assertEqual(metrics(self.get("/api/quarterly/personal/2026/2"))["todos"], 1)

    def test_shared_incidents_late_binding_multiple_tasks_and_frozen_owner(self):
        with at("2025-09-29"):
            incident = Incident.objects.create(jira_key="CASE-1", reason="受理")
            ProjectEvent.objects.create(project=self.event_project, incident=incident, title="故障甲")
            case = EventRemediation.objects.create(incident=incident, owner=self.user)
            short = RemediationTask.objects.create(remediation=case, plan="short", title="限流", assignee=self.user)
        with at("2025-10-10"):
            short.done = True
            short.save()
        with at("2025-11-01"):
            ProjectEvent.objects.create(project=self.second, incident=incident, title="故障甲")
            short.assignee = self.other
            short.save()
            RemediationTask.objects.create(remediation=case, plan="long", title="扩容", done=True, assignee=self.user)
            opened = RemediationTask.objects.create(remediation=case, plan="long", title="后续检查",
                                                     due_date=date(2025, 12, 28), assignee=self.user)
        with at("2026-01-05"):
            opened.delete()
            short.done = False
            short.save()
            self.second.group = None
            self.second.save()
        q4 = self.get()
        self.assertEqual(metrics(q4), {"projects": 2, "todos": 0, "fixes": 2, "open": 1})
        self.assertIn("逾期 3 天", sections(q4)["risks"])
        first = self.get(self.project_url, project_id=self.event_project.pk)
        self.assertEqual(metrics(first), {"incidents": 1, "fixes": 2, "short": 1, "open": 1})
        second = self.get(self.project_url, project_id=self.second.pk)
        self.assertEqual(metrics(second), {"incidents": 1, "fixes": 1, "short": 0, "open": 1})
        rows = self.get(self.project_url + "/evidence", project_id=self.event_project.pk, filter="incidents")
        self.assertEqual(rows["total"], 3)
        self.assertTrue(all(r["projects"] == [{"id": self.event_project.pk, "name": "事件项目甲"}] for r in rows["items"]))
        self.client.force_login(self.other)
        self.assertEqual(metrics(self.get())["fixes"], 0)

    def test_archived_and_later_deleted_projects_and_transaction_rollback(self):
        with at("2025-12-30"):
            self.task()
            self.project.archived_at = timezone.now()
            self.project.status = "paused"
            self.project.save()
            with self.assertRaises(RuntimeError), transaction.atomic():
                self.task()
                raise RuntimeError("roll back")
        self.assertEqual(metrics(self.get())["open"], 1)
        self.assertTrue(self.get(self.project_url, project_id=self.project.pk)["can_write"])
        with at("2026-02-01"):
            self.project.deleted_at = timezone.now()
            self.project.save()
        self.get(self.project_url, status=404, project_id=self.project.pk)
        self.assertEqual(metrics(self.get())["open"], 1)
        self.assertEqual(metrics(self.get("/api/quarterly/personal/2026/1"))["open"], 0)

    def test_ongoing_and_future_quarters_and_invalid_inputs(self):
        with at("2026-03-31T23:59:59"):
            url = "/api/quarterly/personal/2026/1"
            q = self.get(url)
            self.assertEqual((q["ended"], q["as_of"]), (False, "2026-03-31"))
            self.write("finalize", 0, path=url, status=409)
            self.get("/api/quarterly/personal/2026/2", status=400)
        with at("2026-04-01"):
            self.assertEqual(self.write("finalize", 0, path=url)["edition"], 1)
        for suffix in ("2025/5", "2025/0", "900/1"):
            self.get("/api/quarterly/personal/" + suffix, status=400)
        self.write("generate", 0, status=400, reset_keys=["unknown"])
        self.write("save", 0, status=400, changes={"overview": "  "})
        self.write("save", 0, status=400, changes={"risks": "bad\x00"})
        self.get(self.url + "/evidence", status=400, page_size=51)
        self.get(self.url + "/evidence", status=400, filter="other")
        self.get(self.url, status=404, edition=89)

    def test_save_preserve_reset_final_revision_immutable_word_and_evidence(self):
        with at("2025-12-01"):
            for i in range(9):
                Todo.objects.create(milestone=self.milestone, assignee=self.user, title=f"交付 {i}",
                                    status="done", completed_at=timezone.now())
        draft = self.write("save", 0, changes={"results": "个人保留段落", "plans": "明年第一周执行"})
        self.assertEqual(draft["version"], 1)
        self.write("generate", 0, status=409)
        detailed = self.write("generate", 1, style="detail", reset_keys=["plans"])
        self.assertEqual(sections(detailed)["results"], "个人保留段落")
        self.assertNotIn("第一周", sections(detailed)["plans"])
        first = self.write("finalize", 2)
        self.assertEqual((first["status"], first["edition"]), ("final", 1))
        self.write("save", 3, changes={"risks": "不能直改"}, status=409)
        self.write("revise", 3)
        self.write("save", 4, changes={"results": "第二次定稿"})
        final = self.write("finalize", 5)
        self.assertEqual([h["edition"] for h in final["history"]], [2, 1])
        self.assertEqual(sections(self.get(edition=1))["results"], "个人保留段落")
        page = self.get(self.url + "/evidence", filter="todos", page=2, edition=1)
        self.assertEqual((page["total"], len(page["items"])), (9, 4))
        word = self.client.get(self.url + "/export", {"edition": 1})
        self.assertEqual(word.status_code, 200)
        self.assertIn("no-store", word["Cache-Control"])
        document = Document(BytesIO(word.content))
        self.assertAlmostEqual(document.sections[0].page_width.mm, 210, places=1)
        for name in ("Title", "Normal", "Heading 1"):
            fonts = document.styles[name].element.rPr.rFonts
            self.assertEqual(fonts.get(qn("w:eastAsia")), "Microsoft YaHei")
        body = "\n".join(p.text for p in document.paragraphs)
        self.assertIn("定稿 V1", body)
        self.assertIn("个人保留段落", body)
        self.assertNotIn("第二次定稿", body)
        self.assertNotIn("个人保留段落", str(list(Audit.objects.values("before", "after"))))
        self.assertNotIn("个人保留段落", str(self.get(self.project_url, project_id=self.project.pk)))
        # _layout persistence and clean Word export (no empty paragraphs, styled progress/contribution)
        self.write("revise", 6)
        saved_proj = self.write("save", 7, layout="projects", changes={
            "results": "【项目甲】\n整体完成度 80%（4/5）\n已完成核心升级。\n本人贡献：完成 4/5 项。",
        })
        self.assertEqual(saved_proj.get("layout"), "projects")
        word_proj = Document(BytesIO(self.client.get(self.url + "/export").content))
        self.assertTrue(all(p.text.strip() for p in word_proj.paragraphs))
        self.assertIn("本人贡献：完成 4/5 项。", [p.text for p in word_proj.paragraphs])

    def test_personal_content_is_never_addressable_by_other_accounts(self):
        self.write("save", 0, changes={"overview": "属于甲的私稿"})
        self.write("finalize", 1)
        for actor in (self.admin, self.outside, self.other):
            self.client.force_login(actor)
            for path in (self.url, self.url + "/evidence", self.url + "/export"):
                self.get(path, status=400, owner_id=self.user.pk)
                self.get(path, status=400, username=self.user.username)
                self.get(path, status=400, project_id=self.project.pk)
                self.get(path, status=404, edition=1)
            self.write("save", 0, status=400, owner_id=self.user.pk, changes={"overview": "试改"})
            self.assertEqual(self.get()["history"], [])
            self.assertNotIn("属于甲的私稿", str(self.get()))
        self.client.force_login(self.pending)
        self.get(status=403)

    def test_idle_permission_check_never_returns_report_data(self):
        path = "/api/quarterly/access"
        self.write("save", 0, changes={"results": "这段正文不能随复核请求返回"})
        with patch.object(quarterly, "render_quarter", side_effect=AssertionError):
            self.assertEqual(self.get(path), {"viewer": self.user.username, "can_write": True})
            self.get(path, status=400, username=self.other.username)
            self.get(path, status=400, edition=1)
            self.get(path, status=400, project_id=[self.project.pk, self.project.pk])
            self.client.force_login(self.other)
            self.assertEqual(self.get(path, project_id=self.project.pk),
                             {"viewer": self.other.username, "can_write": False})
            self.project.followers.remove(self.other)
            self.get(path, project_id=self.project.pk, status=403)
            self.client.logout()
            self.get(path, status=401)

    def test_project_permission_revocation_blocks_previous_links_and_downloads(self):
        project = self.project
        self.write("save", 0, project=project, changes={"results": "项目成果保密内容"})
        self.write("finalize", 1, project=project)
        self.client.force_login(self.other)
        for suffix in ("", "/evidence", "/export"):
            self.assertEqual(self.client.get(self.project_url + suffix,
                                             {"project_id": project.pk, "edition": 1}).status_code, 200)
        self.assertFalse(self.get(self.project_url, project_id=project.pk)["can_write"])
        self.write("revise", 2, project=project, status=403)
        project.followers.remove(self.other)
        for actor in (self.other, self.outside):
            self.client.force_login(actor)
            for suffix in ("", "/evidence", "/export"):
                for params in ({"edition": 1}, {}):
                    response = self.client.get(self.project_url + suffix, {"project_id": project.pk, **params})
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn("保密内容", response.content.decode())
                    self.assertIn("no-store", response["Cache-Control"])
            self.write("revise", 2, project=project, status=403)
            self.assertNotIn(project.pk, [p["id"] for p in self.get("/api/quarterly/projects")])
        self.client.force_login(self.admin)
        self.assertTrue(self.get(self.project_url, project_id=project.pk)["can_write"])
        self.client.force_login(self.other)
        self.assertTrue(self.get(self.project_url, project_id=self.event_project.pk)["can_write"])
        self.other.is_active = False
        self.other.save()
        self.get(self.project_url + "/export", project_id=self.event_project.pk, status=401)

    def test_finalization_is_atomic(self):
        self.write("save", 0, changes={"results": "草稿文本"})
        with patch.object(QuarterlyEdition.objects, "create", side_effect=RuntimeError("write failed")):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, {"action": "finalize", "version": 1}, content_type="application/json")
        doc = self.get()
        self.assertEqual((doc["version"], doc["status"], doc["history"]), (1, "draft", []))
        self.assertEqual(self.write("finalize", 1)["edition"], 1)

    def test_while_calculating_current_event_reporter_becomes_readonly(self):
        self.client.force_login(self.other)
        project = self.event_project
        project.followers.add(self.other)
        original = quarterly.render_quarter

        def change_reporter(*args):
            result = original(*args)
            project.reporter = self.user
            project.save()
            return result

        with patch.object(quarterly, "render_quarter", side_effect=change_reporter):
            self.assertFalse(self.get(self.project_url, project_id=project.pk)["can_write"])
        self.write("generate", 0, project=project, status=403)

    def test_project_picker_does_not_release_results_after_account_is_disabled(self):
        self.client.force_login(self.admin)
        original = quarterly.can_write_summary

        def disable(*args, **kwargs):
            Person.objects.filter(pk=self.admin.pk).update(is_active=False)
            return original(*args, **kwargs)

        with patch.object(quarterly, "can_write_summary", side_effect=disable):
            response = self.client.get("/api/quarterly/projects")
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.project.name, response.content.decode())


class ConcurrentQuarterTests(TransactionTestCase):
    def test_revoke_during_read_blocks_generated_documents_evidence_and_exports(self):
        owner = Person.objects.create(username="report", role="sre")
        reader = Person.objects.create(username="peer")
        project = Project.objects.create(name="在途权限测试", reporter=owner)
        endpoint = "/api/quarterly/project/2025/4"
        params = {"project_id": project.pk}
        self.client.force_login(owner)
        for index, action in enumerate(("finalize", "revise")):
            response = self.client.post(f"{endpoint}?project_id={project.pk}",
                                        {"action": action, "version": index}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
        self.client.force_login(reader)

        def revoke():
            try:
                project.followers.remove(reader)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            for operation, hook in (("", "render_quarter"), ("/evidence", "evidence_page"), ("/export", "export_word")):
                project.followers.add(reader)
                original = getattr(quarterly, hook)

                def delayed(*args):
                    result = original(*args)
                    pool.submit(revoke).result(timeout=10)
                    return result

                with self.subTest(operation=operation), patch.object(quarterly, hook, side_effect=delayed) as wrapped:
                    response = self.client.get(endpoint + operation, {**params, **({"edition": 1} if operation else {})})
                    wrapped.assert_called_once()
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn("Content-Disposition", response)
                    self.assertIn("no-store", response["Cache-Control"])

    def test_logout_while_generating_personal_word(self):
        self.client.force_login(Person.objects.create(username="owner"))
        session = self.client.session
        original = quarterly.export_word

        def logout(data):
            result = original(data)
            session.delete()
            return result

        with patch.object(quarterly, "export_word", side_effect=logout):
            response = self.client.get("/api/quarterly/personal/2025/4/export")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("Content-Disposition", response)

    def test_two_editors_only_one_initial_write_and_one_finalization(self):
        owner = Person.objects.create(username="report", role="sre")
        second = Person.objects.create(username="partner", role="sre")
        project = Project.objects.create(name="并发", reporter=owner)
        project.followers.add(second)
        url = f"/api/quarterly/project/2025/4?project_id={project.pk}"

        def request(actor, data):
            try:
                client = Client()
                client.force_login(actor)
                barrier.wait(timeout=10)
                return client.post(url, data, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            for action, version in (("generate", 0), ("finalize", 1)):
                barrier = Barrier(2)
                results = [pool.submit(request, actor, {"action": action, "version": version})
                           for actor in (owner, second)]
                self.assertEqual(sorted(result.result(timeout=15) for result in results), [200, 409])
        self.assertEqual(QuarterlySummary.objects.count(), 1)
        self.assertEqual(QuarterlyEdition.objects.count(), 1)


class HistoricalQuarterTests(TestCase):
    def test_upgrade_uses_transition_evidence_and_pause_highwater_exactly_once(self):
        apps = MigrationExecutor(connection).loader.project_state([("ops", "0017_note_knowledge")]).apps
        owner = apps.get_model("ops", "Person").objects.create(username="legacy")
        group = apps.get_model("ops", "ProjectGroup").objects.create(name="历史事件组", kind="events")
        project = apps.get_model("ops", "Project").objects.create(name="历史整改", reporter=owner, group=group)
        events = apps.get_model("ops", "ProjectEvent")
        tasks = apps.get_model("ops", "RemediationTask")
        with at("2025-09-03"):
            event = events.objects.create(project=project, title="旧事件")
            case = apps.get_model("ops", "EventRemediation").objects.create(manual_event=event, owner=owner)
            row = tasks.objects.create(remediation=case, assignee=owner, title="有记录的整改", plan="long", done=True)
            unknown = tasks.objects.create(remediation=case, assignee=owner, title="缺少完成时间", plan="short", done=True)
            before = {"assignee": owner.username, "project_id": project.pk, "remediation_id": case.pk,
                      "done": False, "plan": "long", "title": row.title, "due_date": "2025-09-15"}
            Audit.objects.create(actor="legacy", action="create", object_type="RemediationTask",
                                 object_id=str(row.pk), after=before)
        with at("2025-10-01T00:00:00"):
            changed = {**before, "done": True}
            audit = Audit.objects.create(actor="legacy", action="update", object_type="RemediationTask",
                                         object_id=str(row.pk), before=before, after=changed)
        migrate = import_module("ops.migrations.0018_backfill_work_history").backfill_history
        editor = SimpleNamespace(connection=connection)
        with at("2026-01-01"):
            migrate(apps, editor)
            count = WorkHistory.objects.count()
            migrate(apps, editor)
            self.assertEqual(WorkHistory.objects.count(), count)
        self.client.force_login(Person.objects.get(pk=owner.pk))
        self.assertEqual(metrics(self.client.get("/api/quarterly/personal/2025/3").json())["open"], 1)
        data = self.client.get("/api/quarterly/personal/2025/4").json()
        self.assertTrue(data["warnings"])
        self.assertEqual(metrics(data)["fixes"], 1)
        self.assertNotIn(unknown.title, str(data))
        with at("2026-01-07"):
            WorkHistory.objects.create(kind="pause", record_id=audit.pk, at=timezone.now(), snapshot={})
        with at("2026-02-01"):
            Audit.objects.create(actor="legacy", action="update", object_type="RemediationTask",
                                 object_id=str(row.pk), before=changed, after=before)
            tasks.objects.filter(pk=row.pk).update(done=False)
        with at("2026-04-01"):
            migrate(apps, editor)
            count = WorkHistory.objects.count()
            migrate(apps, editor)
            self.assertEqual(WorkHistory.objects.count(), count)
        first = self.client.get("/api/quarterly/personal/2026/1").json()
        self.assertEqual((metrics(first)["fixes"], metrics(first)["open"]), (0, 1))
        self.assertEqual(metrics(self.client.get("/api/quarterly/personal/2025/4").json())["fixes"], 1)

    def test_baseline_is_not_a_recent_update_or_a_known_creation_date(self):
        apps = MigrationExecutor(connection).loader.project_state([("ops", "0017_note_knowledge")]).apps
        owner = apps.get_model("ops", "Person").objects.create(username="old-owner")
        group = apps.get_model("ops", "ProjectGroup").objects.create(name="未留审计项目组", kind="events")
        project = apps.get_model("ops", "Project").objects.create(name="历史整改", reporter=owner, group=group)
        with at("2025-10-10"):
            event = apps.get_model("ops", "ProjectEvent").objects.create(project=project, title="旧事件")
            case = apps.get_model("ops", "EventRemediation").objects.create(manual_event=event, owner=owner)
            tasks = apps.get_model("ops", "RemediationTask")
            unverified = tasks.objects.create(remediation=case, assignee=owner, title="时间待查", plan="short")
            recorded = tasks.objects.create(remediation=case, assignee=owner, title="有记录", plan="long")
        with at("2025-11-15"):
            Audit.objects.create(actor="old-owner", action="update", object_type="RemediationTask",
                                 object_id=str(recorded.pk), after={
                                     "project_id": project.pk, "title": recorded.title, "plan": recorded.plan,
                                     "remediation_id": case.pk, "assignee": owner.username, "done": False,
                                 })
        self.client.force_login(Person.objects.get(pk=owner.pk))
        migrate = import_module("ops.migrations.0018_backfill_work_history").backfill_history
        with at("2026-01-01"):
            migrate(apps, SimpleNamespace(connection=connection))
            overview = self.client.get("/api/analytics").json()["projects"][0]
            self.assertEqual(overview["days_since_update"], 47)
            current = self.client.get("/api/work-items").json()
            self.assertEqual(len(current), 2)
            self.assertTrue(all(row["created_at"] is None for row in current))
            records = self.client.get("/api/quarterly/personal/2026/1/evidence").json()["items"]
            row = next(item for item in records if item["title"] == unverified.title)
            self.assertTrue(row["time_unverified"])
            self.assertEqual(row["day"], "")

    def test_repeat_upgrade_preserves_unknown_completion_and_normalizes_local_audit_times(self):
        apps = MigrationExecutor(connection).loader.project_state([("ops", "0017_note_knowledge")]).apps
        owner = apps.get_model("ops", "Person").objects.create(username="before-rollover")
        group = apps.get_model("ops", "ProjectGroup").objects.create(name="复升测试", kind="events")
        project = apps.get_model("ops", "Project").objects.create(name="项目甲", reporter=owner)
        milestone = apps.get_model("ops", "Milestone").objects.create(project=project, title="历史记录")
        event_project = apps.get_model("ops", "Project").objects.create(name="事件甲", reporter=owner, group=group)
        moment = timezone.make_aware(datetime(2026, 1, 1))
        with at("2026-01-01T00:00:00.002"):
            event = apps.get_model("ops", "ProjectEvent").objects.create(project=event_project, title="历史事件")
            case = apps.get_model("ops", "EventRemediation").objects.create(manual_event=event, owner=owner)
            apps.get_model("ops", "RemediationTask").objects.create(
                remediation=case, assignee=owner, title="历史整改", plan="short", done=True,
            )
            ordinary = apps.get_model("ops", "Todo")
            for completed in (None, moment):
                ordinary.objects.create(milestone=milestone, title="无法核实", version=4, status="done",
                                        assignee=owner, completed_at=completed)
            known = ordinary.objects.create(milestone=milestone, title="可核实", status="done",
                                            assignee=owner, completed_at=moment)
            audit = Audit.objects.create(actor=owner.username, action="create", object_type="Todo",
                                         object_id=str(known.pk), after={
                                             "project_id": project.pk, "milestone_id": milestone.pk,
                                             "title": known.title, "status": "done", "assignee": owner.username,
                                             "created_at": "2025-12-31T23:59:59.999999+08:00",
                                             "completed_at": "2026-01-01T00:00:00+08:00",
                                         })
        migrate = import_module("ops.migrations.0018_backfill_work_history").backfill_history
        with at("2026-01-02"):
            migrate(apps, SimpleNamespace(connection=connection))
        facts = WorkHistory.objects.filter(kind__in=("todo", "fix")).order_by("pk")
        self.assertEqual(facts.count(), 4)
        self.assertEqual(sum(bool(f.snapshot.get("unknown_completion")) for f in facts), 3)
        self.assertEqual(facts.get(kind="todo", record_id=known.pk).at, moment)
        before = list(facts.values_list("pk", flat=True))
        for day in ("2026-02-01", "2026-03-01"):
            with at(day):
                WorkHistory.objects.create(kind="pause", record_id=audit.pk, at=timezone.now(), snapshot={})
                migrate(apps, SimpleNamespace(connection=connection))
                self.assertEqual(list(facts.values_list("pk", flat=True)), before)
        self.client.force_login(Person.objects.get(pk=owner.pk))
        for year, quarter, count in ((2025, 4, 0), (2026, 1, 1)):
            stat = metrics(self.client.get(f"/api/quarterly/personal/{year}/{quarter}").json())
            self.assertEqual((stat["todos"], stat["fixes"]), (count, 0))
