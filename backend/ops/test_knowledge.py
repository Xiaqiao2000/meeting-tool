import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import knowledge, notes
from .models import (
    Audit, EventRemediation, Incident, Milestone, Person, Project, ProjectEvent, ProjectGroup,
    ProjectNote, ProjectNoteMetadata, RemediationJira, RemediationTask, Todo,
)


class KnowledgeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = Person.objects.create_user("writer", first_name="发布人")
        cls.reporter = Person.objects.create_user("reporter", first_name="汇报人甲")
        cls.reader = Person.objects.create_user("reader")
        cls.sre = Person.objects.create_user("operator", role="sre")
        cls.pending = Person.objects.create_user("pending", role="pending")
        cls.group = ProjectGroup.objects.create(name="事件组", kind="events")
        cls.project = Project.objects.create(name="主项目", group=cls.group, reporter=cls.reporter, risk="跟踪容量")
        cls.project.followers.add(cls.author)
        cls.other = Project.objects.create(name="协作项目", group=cls.group, reporter=cls.author)
        cls.incident = Incident.objects.create(jira_key="INC-10", reason="共享告警")
        cls.event = ProjectEvent.objects.create(project=cls.project, incident=cls.incident, title="主项目入口")
        cls.shared = ProjectEvent.objects.create(project=cls.other, incident=cls.incident, title="协作入口")
        cls.private = ProjectEvent.objects.create(project=cls.other, title="独立事件")
        shared_case = EventRemediation.objects.create(incident=cls.incident, owner=cls.author)
        private_case = EventRemediation.objects.create(manual_event=cls.private, owner=cls.author)
        cls.task = RemediationTask.objects.create(
            remediation=shared_case, plan="short", assignee=cls.author, title="修正配置"
        )
        cls.private_task = RemediationTask.objects.create(
            remediation=private_case, plan="long", assignee=cls.author, title="专属整改"
        )
        RemediationJira.objects.create(task=cls.task, jira_gateway=False, jira_key="FIX-11", state="synced",
                                       payload={"project_id": cls.project.pk})
        cls.milestone = Milestone.objects.create(project=cls.other, title="历史阶段")
        cls.todo = Todo.objects.create(
            milestone=cls.milestone, title="普通任务", assignee=cls.author, jira_key="TASK-2"
        )
        cls.notes = f"/api/projects/{cls.project.pk}/notes"
        cls.other_notes = f"/api/projects/{cls.other.pk}/notes"

    def setUp(self):
        self.client.force_login(self.author)

    def create(self, **kwargs):
        payload = {"title": "排查笔记", "content": "复核日志", **kwargs}
        response = self.client.post(self.notes, payload, content_type="application/json")
        self.assertEqual(response.status_code, 201)
        return response.json()

    def test_local_targets_shared_incident_and_disappearing_links(self):
        choices = self.client.get(self.notes + "/options").json()
        self.assertEqual(choices["events"], [{"id": self.event.pk, "title": self.event.title}])
        self.assertEqual(choices["remediations"], [
            {"id": self.task.pk, "event_id": self.event.pk, "title": "修正配置", "plan": "short"}
        ])
        self.assertEqual(choices["jira_keys"], ["FIX-11", "INC-10"])
        other = self.client.get(self.other_notes + "/options").json()
        self.assertEqual(other["jira_keys"], ["FIX-11", "INC-10", "TASK-2"])
        self.assertEqual({r["id"]: r["event_id"] for r in other["remediations"]},
                         {self.task.pk: self.shared.pk, self.private_task.pk: self.private.pk})
        created = self.create(
            event_ids=[self.event.pk], remediation_ids=[self.task.pk], jira_keys=["FIX-11", "INC-10"],
            tags=[" 服务治理 ", "服务治理", "数据库"],
        )
        self.assertEqual(created["tags"], ["服务治理", "数据库"])
        self.assertEqual(created["remediations"], choices["remediations"])
        path = f"{self.notes}/{created['id']}"
        changed = self.client.patch(path, {"version": 1, "content": "复核执行结果"}, content_type="application/json")
        self.assertEqual(changed.json()["event_ids"], [self.event.pk])
        self.project.group = None
        self.project.save()
        for result in [self.client.get(path).json(), *self.client.get(path + "/history").json(),
                       self.client.get(self.notes + "/handover").json()["items"][0]]:
            self.assertEqual(result["event_ids"], [])
            self.assertEqual(result["remediation_ids"], [])
            self.assertEqual(result["jira_keys"], [])
        self.assertIn("FIX-11", self.client.get(self.other_notes + "/options").json()["jira_keys"])

    def test_reject_foreign_targets_invalid_arrays_and_stale_edits_without_partial_write(self):
        original = self.create(tags=["基线"])
        path = f"{self.notes}/{original['id']}"
        for invalid in (
            {"event_ids": [self.shared.pk]}, {"remediation_ids": [self.private_task.pk]},
            {"jira_keys": ["TASK-2"]}, {"jira_keys": ["伪造-1"]}, {"event_ids": [True]},
            {"tags": ["  "]}, {"tags": ["a\nb"]}, {"tags": "非法"}, {"tags": ["长" * 25]},
            {"tags": ["a"] * 11}, {"jira_keys": ["FIX-11"] * 21}, {"remediation_ids": [2**64]},
        ):
            with self.subTest(invalid=invalid):
                payload = {"version": 1, "title": "错误变更", **invalid}
                self.assertEqual(self.client.patch(path, payload, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(path).json(), original)
        self.assertEqual(len(self.client.get(path + "/history").json()), 1)
        self.assertEqual(self.client.patch(path, {"version": 1, "tags": []}, content_type="application/json").status_code, 200)
        stale = self.client.patch(path, {"version": 1, "tags": ["过期"]}, content_type="application/json")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.client.get(path).json()["tags"], [])
        self.assertEqual(ProjectNoteMetadata.objects.count(), 1)

    def test_jira_search_checks_the_current_project_for_each_match(self):
        created = self.create(jira_keys=["FIX-11", "INC-10"])
        second = ProjectNote.objects.create(project=self.other, author=self.author, title="参考记录", content="协作记录")
        ProjectNoteMetadata.objects.create(note=second, jira_keys=["FIX-11", "TASK-2"])

        def find(keyword, **params):
            data = self.client.get("/api/knowledge", {"q": keyword, **params}).json()
            return {row["id"] for row in data["items"]}

        self.assertEqual(find("fix-11"), {created["id"], second.pk})
        self.assertEqual(find("FIX-11", project_id=self.project.pk), {created["id"]})
        self.assertEqual(find("TASK-2"), {second.pk})
        self.assertEqual(find("INC-10"), {created["id"]})
        self.assertEqual(len(self.client.get(self.notes, {"q": "FIX-11"}).json()), 1)
        self.event.delete()
        self.assertEqual(find("FIX-11"), {second.pk})
        self.assertEqual(find("INC-10"), set())
        self.milestone.deleted = True
        self.milestone.save()
        self.assertEqual(find("TASK-2"), set())
        self.assertEqual(self.client.get(self.notes, {"q": "FIX-11"}).json(), [])

    def test_private_favorites_and_cross_project_search(self):
        created = self.create(tags=["数据库慢查询"], category="troubleshooting")
        old = ProjectNote.objects.create(
            project=self.other, author=self.author, title="数据库手册", content="配置核对", pinned=True
        )
        path = f"{self.notes}/{created['id']}"
        search = "/api/knowledge"
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(search, {"q": "数据库", "page_size": 1}).json()["items"][0]["id"], old.pk)
        second = self.client.get(search, {"q": "数据库", "page_size": 1, "page": 2}).json()
        self.assertEqual(second["total"], 2)
        self.assertEqual(second["items"][0]["id"], created["id"])
        self.assertFalse(second["items"][0]["can_edit"])
        self.assertEqual(self.client.get(search, {"tag": "数据库"}).json()["total"], 0)
        self.assertEqual(self.client.get(search, {"tag": "数据库慢查询"}).json()["total"], 1)
        self.assertEqual(self.client.get(search, {"project_id": self.other.pk, "category": "other"}).json()["total"], 1)
        self.assertEqual(self.client.get(search, {"page_size": 101}).status_code, 400)
        self.assertEqual(self.client.get(search, {"page": "x"}).status_code, 400)
        self.assertEqual(self.client.get(search, {"project_id": "0"}).status_code, 400)
        for _ in range(2):
            result = self.client.post(path + "/favorite", {"favorite": True}, content_type="application/json")
            self.assertEqual(result.json(), {"favorite": True})
        self.assertEqual(self.client.get(search, {"favorite": 1}).json()["total"], 1)
        self.assertEqual(self.client.get(self.notes, {"favorite": 1}).json()[0]["id"], created["id"])
        self.assertEqual(self.client.get(path).json()["version"], 1)
        self.assertEqual(self.client.post(
            path + "/favorite", {"favorite": False, "user": self.author.username}, content_type="application/json"
        ).status_code, 400)
        self.assertEqual(self.client.post(
            f"{self.other_notes}/{created['id']}/favorite", {"favorite": True}, content_type="application/json"
        ).status_code, 404)
        self.client.force_login(self.author)
        self.assertFalse(self.client.get(path).json()["favorite"])
        self.assertEqual(self.client.get(search, {"favorite": 1}).json()["total"], 0)
        self.client.force_login(self.reader)
        self.client.post(path + "/favorite", {"favorite": False}, content_type="application/json")
        self.assertEqual(self.client.get(search, {"favorite": 1}).json()["total"], 0)
        self.assertEqual(Audit.objects.filter(object_type="ProjectNote").count(), 1)

    def test_smart_search_ranks_filtered_matches_and_returns_source_snippets(self):
        self.client.force_login(self.reporter)
        self.event.occurred_at = timezone.now()
        self.event.save()
        content = "排查说明" * 70 + "确认连接 timeout <span>原文</span>。"
        target = self.create(title="MySQL 连接超时", content=content, tags=["数据库"],
                             event_ids=[self.event.pk], category="troubleshooting")
        lower = self.create(title="置顶说明", content="mysql 连接超时", pinned=True)
        self.create(title="Redis 连接超时")
        ProjectNote.objects.create(project=self.other, author=self.author, title="MySQL 连接超时", content="其他项目")
        params = {"smart": 1, "q": "上次 MySQL 连接超时是怎么处理的？", "page_size": 1, "project_id": self.project.pk}

        def search(**extra):
            return self.client.get("/api/knowledge", {**params, **extra}).json()

        self.assertEqual(search(smart=0)["total"], 0)
        result = search()
        self.assertEqual(result["total"], 2)
        item = result["items"][0]
        self.assertEqual(item["id"], target["id"])
        self.assertIn(item["match_excerpt"], content)
        self.assertIn("timeout <span>原文</span>", item["match_excerpt"])
        self.assertIn("超时", item["matched_terms"])
        self.assertIn("正文", item["match_fields"])
        self.assertEqual(item["events"][0]["occurred_at"], self.event.occurred_at.isoformat())
        self.assertEqual(search(page=100)["items"][0]["id"], lower["id"])
        self.assertEqual(search(category="troubleshooting", tag="数据库")["total"], 1)
        self.assertEqual(search(favorite=1)["total"], 0)
        self.assertEqual(search(pinned=1)["items"][0]["id"], lower["id"])
        self.assertEqual(search(q="MySQL 不存在的词")["total"], 0)
        self.assertEqual(self.client.get("/api/knowledge", {"smart": 1, "q": "a"*201}).status_code, 400)

    def test_smart_search_keeps_identifiers_and_rechecks_live_links(self):
        target = self.create(jira_keys=["FIX-11"], tags=["回退"], event_ids=[self.event.pk],
                             remediation_ids=[self.task.pk])
        params = {"smart": 1, "q": "帮我找一下 fix-11 的回滚步骤"}
        result = self.client.get("/api/knowledge", params).json()
        self.assertEqual([item["id"] for item in result["items"]], [target["id"]])
        self.assertEqual(set(result["items"][0]["match_fields"]), {"Jira", "标签"})
        linked = {"smart": 1, "q": "主项目入口 修正配置"}
        self.assertEqual(set(self.client.get("/api/knowledge", linked).json()["items"][0]["match_fields"]),
                         {"事件", "整改"})
        self.event.delete()
        self.assertEqual(self.client.get("/api/knowledge", params).json()["total"], 0)
        self.assertEqual(self.client.get("/api/knowledge", linked).json()["total"], 0)

    def test_smart_search_relaxes_multi_concept_queries_with_or_scoring(self):
        note = self.create(title="MySQL 连接超时排查", content="遇到 OOM 或连接池打满时先检查慢查询日志", tags=["数据库"])
        # 3+ concepts where one extra term ("告警") is absent still matches via relaxed OR weighting (>= half hit)
        res = self.client.get("/api/knowledge", {"smart": 1, "q": "生产环境 MySQL 连接超时 告警 怎么处理"}).json()
        self.assertEqual([item["id"] for item in res["items"]], [note["id"]])
        # Synonym expansion for OOM -> 内存溢出
        oom = self.client.get("/api/knowledge", {"smart": 1, "q": "内存溢出"}).json()
        self.assertEqual([item["id"] for item in oom["items"]], [note["id"]])

    def test_history_rechecks_identity_permissions_and_deletion(self):
        created = self.create(content="更正前")
        path = f"{self.notes}/{created['id']}"
        self.client.patch(path, {"version": 1, "content": "已更正"}, content_type="application/json")
        for person in (self.author, self.sre, self.reporter):
            self.client.force_login(person)
            response = self.client.get(path + "/history")
            self.assertEqual([row["content"] for row in response.json()], ["已更正", "更正前"])
            self.assertIn("no-store", response["Cache-Control"])
        self.project.reporter = self.reader
        self.project.save()
        self.assertEqual(self.client.get(path + "/history").status_code, 403)
        self.assertEqual(self.client.get(path).json()["content"], "已更正")
        self.assertEqual(self.client.get(f"{self.other_notes}/{created['id']}/history").status_code, 404)
        self.client.force_login(self.sre)
        Person.objects.filter(pk=self.sre.pk).update(role="member")
        self.assertEqual(self.client.get(path + "/history").status_code, 403)
        self.client.force_login(self.pending)
        for url in (path + "/history", "/api/knowledge", self.notes + "/handover", self.notes + "/options"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.author)
        self.project.deleted_at = timezone.now()
        self.project.save()
        for url in (path + "/history", path, self.notes + "/handover", self.notes + "/options"):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get("/api/knowledge").json()["total"], 0)
        self.assertEqual(self.client.post(path + "/favorite", {"favorite": True}, content_type="application/json").status_code, 404)
        self.project.deleted_at = None
        self.project.save()
        self.client.delete(path, {"version": 2}, content_type="application/json")
        self.assertEqual(self.client.get(path + "/history").status_code, 404)
        self.assertEqual(self.client.get("/api/knowledge").json()["total"], 0)

    def test_role_change_after_login_blocks_stale_history_and_writes(self):
        created = self.create(content="旧稿")
        path = f"{self.notes}/{created['id']}"
        requests = RequestFactory()
        read = requests.get(path + "/history")
        write = requests.patch(path, {"version": 1, "content": "错误写入"}, content_type="application/json")
        read.user = write.user = self.sre
        Person.objects.filter(pk=self.sre.pk).update(role="member")
        denied = knowledge.history(read, project_id=self.project.pk, pk=created["id"])
        self.assertEqual(denied.status_code, 403)
        self.assertIn("no-store", denied["Cache-Control"])
        self.assertEqual(notes.notes(write, project_id=self.project.pk, pk=created["id"]).status_code, 403)
        self.assertEqual(ProjectNote.objects.get(pk=created["id"]).content, "旧稿")
        for url in (path, self.notes, self.notes + "/handover", "/api/knowledge"):
            self.assertIn("no-store", self.client.get(url)["Cache-Control"])

    def test_attachments_and_metadata_share_revision_and_rollback(self):
        def save(data, *names):
            return self.client.post(self.notes + "/save", {
                "note": json.dumps(data), "file": [SimpleUploadedFile(name, b"data") for name in names],
            })

        with TemporaryDirectory() as root, override_settings(OPS_NOTE_ATTACHMENT_DIR=root):
            created = save({"title": "经验", "content": "操作步骤", "tags": ["初稿"]}, "排查记录.txt").json()
            path = f"{self.notes}/{created['id']}"
            first = created["attachments"][0]["id"]
            payload = {"id": created["id"], "version": 1, "remove": [first], "tags": ["复核"]}
            self.assertEqual(save(payload, "a.txt", "failed.html").status_code, 400)
            self.assertEqual(self.client.get(path).json(), created)
            self.assertEqual(len(list(Path(root).iterdir())), 1)
            self.assertEqual(self.client.get("/api/knowledge", {"q": "排查记录"}).json()["total"], 1)
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(save(payload, "发布版.txt").status_code, 200)
            upload = self.client.post(path + "/attachments", {"file": SimpleUploadedFile("附录.txt", b"data")}).json()
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.delete(f"{path}/attachments/{upload['id']}").status_code, 204)
            revisions = self.client.get(path + "/history").json()
            self.assertEqual([item["version"] for item in revisions], [4, 3, 2, 1])
            self.assertEqual([item["attachments"] for item in revisions],
                             [["发布版.txt"], ["发布版.txt", "附录.txt"], ["发布版.txt"], ["排查记录.txt"]])
            self.assertEqual([item["tags"] for item in revisions], [["复核"], ["复核"], ["复核"], ["初稿"]])
            self.assertEqual(self.client.get("/api/knowledge", {"q": "排查记录"}).json()["total"], 0)
            self.assertEqual(self.client.get(f"{path}/attachments/{first}").status_code, 404)

    def test_handover_prioritizes_onboarding_and_excludes_deleted_and_foreign_notes(self):
        self.create(title="交接手册", category="onboarding", event_ids=[self.event.pk],
                    remediation_ids=[self.task.pk], jira_keys=["FIX-11"], tags=["值班"])
        self.client.force_login(self.reporter)
        self.create(title="重要变更", pinned=True)
        self.create(title="操作手册")
        ProjectNote.objects.create(project=self.other, author=self.author, title="项目二", content="其他流程")
        ProjectNote.objects.create(project=self.project, author=self.author, title="旧稿", content="已作废",
                                   deleted_at=timezone.now())
        self.client.force_login(self.reader)
        summary = self.client.get(self.notes + "/handover").json()
        self.assertEqual([item["title"] for item in summary["items"]], ["交接手册", "重要变更", "操作手册"])
        self.assertEqual(summary["counts"], {"notes": 3, "pinned": 1, "attachments": 0})
        for term in ("主项目", "汇报人甲", "发布人", "跟踪容量", "修正配置", "主项目入口", "FIX-11", "值班"):
            self.assertIn(term, summary["text"])
        self.assertNotIn("其他流程", summary["text"])
        self.assertNotIn("已作废", summary["text"])

    def test_legacy_history_only_uses_known_project_and_version_facts(self):
        note = ProjectNote.objects.create(
            project=self.project, author=self.author, title="旧稿", content="现文", version=3
        )
        first = {
            "id": note.pk, "project_id": self.project.pk, "version": 1, "title": "旧稿", "content": "最初",
            "category": "other", "pinned": False, "author": self.author.username,
        }
        audit = Audit.objects.create(object_type="ProjectNote", object_id=str(note.pk), action="create",
                                     actor=self.author.username, after=first)
        Audit.objects.create(object_type="ProjectNote", object_id=str(note.pk), action="update",
                             actor=self.author.username, after={**first, "project_id": self.other.pk,
                                                               "version": 2, "content": "跨项目记录"})
        history = self.client.get(f"{self.notes}/{note.pk}/history").json()
        self.assertEqual([row["version"] for row in history], [3, 1])
        self.assertEqual(history[1]["at"], audit.at.isoformat())
        self.assertFalse(history[1]["attachments_known"])
        self.assertEqual(history[1]["tags"], [])
        Audit.objects.create(object_type="ProjectNote", object_id=str(note.pk), action="update",
                             actor=self.author.username, before={**first, "version": 2}, after=None)
        history = self.client.get(f"{self.notes}/{note.pk}/history").json()
        self.assertEqual([row["version"] for row in history], [3, 2, 1])
        self.assertIsNone(history[1]["at"])
        self.assertFalse(history[1]["attachments_known"])

    def test_cross_project_search_resolves_only_current_links_in_a_fixed_query_budget(self):
        def query_count():
            statements = []

            def capture(execute, sql, params, many, context):
                statements.append(sql.split(None, 1)[0])
                return execute(sql, params, many, context)

            with connection.execute_wrapper(capture):
                rows = self.client.get("/api/knowledge", {"q": self.other.name}).json()["items"]
            for row in rows:
                self.assertEqual(row["remediations"][0]["event_id"], self.shared.pk)
                self.assertEqual(row["jira_keys"], ["TASK-2", "FIX-11"])
            return len(rows), len(statements)

        def create_linked():
            note = ProjectNote.objects.create(project=self.other, author=self.author, title="排查", content="说明")
            ProjectNoteMetadata.objects.create(note=note, remediation_ids=[self.task.pk], jira_keys=["TASK-2", "FIX-11"])

        create_linked()
        count, baseline = query_count()
        self.assertEqual(count, 1)
        for _ in range(8):
            create_linked()
        self.assertEqual(query_count(), (9, baseline))
        self.todo.deleted = True
        self.todo.save()
        items = self.client.get("/api/knowledge").json()["items"]
        self.assertTrue(all(item["jira_keys"] == ["FIX-11"] for item in items))


class ConcurrentKnowledgeTests(TransactionTestCase):
    def test_two_editors_and_simultaneous_bookmarks(self):
        writer = Person.objects.create_user("writer")
        reporter = Person.objects.create_user("reporter")
        project = Project.objects.create(name="知识库并发校验", reporter=reporter)
        project.followers.add(writer)
        note = ProjectNote.objects.create(project=project, author=writer, title="发布手册", content="初稿")
        path = f"/api/projects/{project.pk}/notes/{note.pk}"

        def update(actor, bookmark):
            try:
                client = Client()
                client.force_login(actor)
                gate.wait(timeout=10)
                if bookmark:
                    return client.post(path + "/favorite", {"favorite": True}, content_type="application/json").status_code
                change = {"version": 1, "content": actor.username, "tags": [actor.username]}
                return client.patch(path, change, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            for bookmark, expected in ((False, [200, 409]), (True, [200, 200])):
                gate = Barrier(2)
                results = [pool.submit(update, person, bookmark) for person in (writer, reporter)]
                self.assertEqual(sorted(result.result(timeout=15) for result in results), expected)
        note.refresh_from_db()
        self.assertEqual(note.version, 2)
        self.assertEqual(note.metadata.tags, [note.content])
        self.assertEqual(note.favorites.count(), 2)
        self.assertEqual(Audit.objects.filter(object_type="ProjectNote").count(), 1)
        self.client.force_login(writer)
        history = self.client.get(path + "/history").json()
        self.assertEqual([row["content"] for row in history], [note.content, "初稿"])
